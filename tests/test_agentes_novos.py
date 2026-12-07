"""Contratos dos agentes novos, sem CLIs, modelos ou serviços externos.

Os servidores de teste usam portas efêmeras e os arquivos ficam em diretórios
temporários. Os únicos processos reais são pequenos produtores de JSONL Python.
"""
from contextlib import closing
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import URLError

from leis import config
from leis.app import local_llm, motores
from leis.app.conversas import Conversas
from leis.app.servidor import Servidor


def sse(corpo):
    """Decodifica o protocolo público da LIA, preservando ordem e payloads."""
    eventos = []
    for bloco in corpo.strip().split("\n\n"):
        evento, dado = bloco.splitlines()
        if not evento.startswith("event: ") or not dado.startswith("data: "):
            raise AssertionError(f"SSE inválido: {bloco!r}")
        eventos.append((evento[7:], json.loads(dado[6:])))
    return eventos


def chamada(nome, argumentos):
    return {"function": {"name": nome, "arguments": argumentos}}


def ollama_linhas(*mensagens):
    return [json.dumps({"message": m, "done": i == len(mensagens) - 1},
                       ensure_ascii=False) + "\n" for i, m in enumerate(mensagens)]


def openai_linhas(*deltas):
    return ["data: " + json.dumps({"choices": [{"delta": d}]}, ensure_ascii=False)
            + "\n\n" for d in deltas] + ["data: [DONE]\n\n"]


class BaseTemporaria(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.pasta = Path(tmp.name)
        self.db = self.pasta / "leis.db"
        self.saidas = self.pasta / "saidas"
        with closing(sqlite3.connect(self.db)) as con, con:
            con.executescript(config.SCHEMA.read_text(encoding="utf-8"))
            con.execute("""INSERT INTO normas
                (id, caminho, raiz, esfera, uf, municipio, municipio_slug,
                 tipo_slug, titulo, fonte, texto, sha256, indexado_em)
                VALUES (1, 'lei.md', 'extra', 'municipal', 'BA', 'Barra do Choça', ?,
                 'lei-organica', 'Lei Orgânica', 'https://example.org/lei',
                 'Mandato do prefeito.', 'x', '2026')""", (config.MUNICIPIO_FOCO,))
            con.execute("""INSERT INTO dispositivos (norma_id, ordem, rotulo, artigo, texto)
                VALUES (1, 1, 'Art. 1º', '1', 'Mandato do prefeito: quatro anos.')""")
            con.execute("INSERT INTO meta VALUES ('indexado_em', '2026')")
        ambiente = patch.dict(os.environ, {
            "LIA_OPENAI_LOCAL_KEY": "", "LIA_OPENAI_LOCAL_MODEL": "",
            "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost",
            "OLLAMA_MODELS": str(self.pasta / "modelos"),
        })
        ambiente.start()
        self.addCleanup(ambiente.stop)

    def iniciar_http(self, servidor):
        thread = threading.Thread(target=servidor.serve_forever, daemon=True,
                                  kwargs={"poll_interval": 0.01})
        thread.start()

        def fechar():
            servidor.shutdown()
            servidor.server_close()
            thread.join(timeout=3)
            self.assertFalse(thread.is_alive(), "Servidor de teste não encerrou")

        self.addCleanup(fechar)
        return servidor

    def fake(self, responder=None, modelos=None):
        """Registra requisições; responder recebe handler, corpo e número da chamada."""
        pedidos, erros = [], []
        modelos = modelos if modelos is not None else ["qwen3:8b"]

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                pedidos.append((self.path, dict(self.headers), None))
                if self.path == "/api/tags":
                    dados = {"models": [{"name": m} for m in modelos]}
                elif self.path == "/v1/models":
                    dados = {"data": [{"id": m} for m in modelos]}
                else:
                    self.send_error(404)
                    return
                self.enviar(200, [json.dumps(dados)])

            def do_POST(self):
                try:
                    corpo = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    pedidos.append((self.path, dict(self.headers), corpo))
                    numero = sum(p[2] is not None for p in pedidos)
                    responder(self, corpo, numero)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass  # Esperado quando a LIA cancela uma resposta em andamento.
                except Exception as erro:
                    erros.append(erro)
                    self.send_error(500)

            def enviar(self, status, linhas, tipo="application/x-ndjson"):
                self.send_response(status)
                self.send_header("Content-Type", tipo)
                self.end_headers()
                for linha in linhas:
                    self.wfile.write(linha.encode("utf-8"))
                    self.wfile.flush()

        servidor = self.iniciar_http(ThreadingHTTPServer(("127.0.0.1", 0), Handler))
        self.addCleanup(lambda: self.assertEqual(erros, [], "Falha no servidor fake"))
        url = "http://127.0.0.1:" + str(servidor.server_port)
        ambiente = patch.dict(os.environ, {
            "LIA_OLLAMA_URL": url, "LIA_OPENAI_LOCAL_URL": url + "/v1",
        })
        ambiente.start()
        self.addCleanup(ambiente.stop)
        return pedidos

    def executar(self, motor="ollama", modelo="qwen3:8b", mensagens=None):
        return list(local_llm.executar_local(
            motor, modelo, self.db,
            {"mensagens": mensagens or [{"papel": "usuario", "texto": "Mandato"}]},
            "", threading.Event(), saidas=self.saidas, lock_saidas=threading.RLock()))

    def assertResposta(self, eventos, texto):
        self.assertEqual([v for t, v in eventos if t == "erro"], [])
        self.assertEqual(eventos[-1], ("fim", texto))
        self.assertEqual("".join(v for t, v in eventos if t == "texto"), texto)


class TestAgy(unittest.TestCase):
    def test_parser_sessao_ferramentas_deduplicadas_e_deltas(self):
        comando = 'python -m leis norma 1 --artigo 1'
        passo = {"event": "step_update", "step_update": {
            "step_type": "tool", "step_index": 2,
            "tool_info": {"parameters": {"CommandLine": comando}}}}
        outro = json.loads(json.dumps(passo))
        outro["step_update"]["step_index"] = 3
        registros = [
            {"event": "init", "conversation_id": "sessao-agy"}, passo, passo, outro,
            {"event": "step_update", "step_update": {
                "step_type": "agent_response", "text_delta": "Olá "}},
            {"event": "step_update", "step_update": {
                "step_type": "agent_response", "text_delta": "mundo"}},
            {"event": "result", "result": {"status": "SUCCESS", "response": "Olá mundo"}},
        ]
        with patch.object(motores, "descrever_comando", wraps=motores.descrever_comando) as descrever:
            eventos = list(motores.eventos_agy(map(json.dumps, registros)))
        self.assertEqual(eventos, [("sessao", "sessao-agy"),
            ("etapa", "Lendo norma 1, art. 1…"), ("etapa", "Lendo norma 1, art. 1…"),
            ("texto", "Olá "), ("texto", "mundo"), ("fim", "Olá mundo")])
        self.assertEqual(descrever.call_count, 2)

    def test_parser_resultado_sem_delta_e_erros_terminais(self):
        casos = [
            ({"event": "result", "result": {"status": "SUCCESS", "response": "Resposta"}},
             [("texto", "Resposta"), ("fim", "Resposta")]),
            ({"event": "result", "result": {"status": "SUCCESS", "response": "",
              "denied_actions": [{"action": "command", "display_name": "Bash"}]}},
             [("erro", "O Antigravity bloqueou uma permissão necessária para consultar a base.")]),
            ({"event": "result", "result": {"status": "FAILED", "error": "Falhou"}},
             [("erro", "Falhou")]),
            ({"event": "result", "result": {"status": "CANCELLED", "message": "Cancelado"}},
             [("erro", "Cancelado")]),
            ({"event": "result", "result": {}}, [("erro", motores.FALHA_AGENTE)]),
            ({"event": "error", "message": "Erro explícito"}, [("erro", "Erro explícito")]),
            ({"event": "error", "error": "Falha do agente"}, [("erro", "Falha do agente")]),
            ({"event": "error"}, [("erro", motores.FALHA_AGENTE)]),
        ]
        for registro, esperado in casos:
            with self.subTest(registro=registro):
                linhas = ["inválido", "[]", json.dumps(registro),
                          json.dumps({"event": "init", "conversation_id": "ignorada"})]
                self.assertEqual(list(motores.eventos_agy(linhas)), esperado)

    def test_comando_permissoes_modelo_sessao_e_limite_do_prompt(self):
        for sessao in (None, "sessao-anterior"):
            for modelo in (None, "modelo-agy"):
                with self.subTest(sessao=sessao, modelo=modelo):
                    conversa = {"mensagens": [
                        {"papel": "lia", "texto": "histórico " * 30000},
                        {"papel": "usuario", "texto": "pergunta " * 30000}]}
                    if sessao:
                        conversa["sessoes"] = {"agy": sessao}
                    cmd, entrada = motores.comando_agente(
                        "agy", "agy.exe", conversa, "memória " * 10000, modelo=modelo)
                    self.assertIsNone(entrada)
                    self.assertEqual(cmd[0], "agy.exe")
                    for flag, valor in (("--output-format", "stream-json"),
                                        ("--mode", "accept-edits")):
                        self.assertEqual(cmd[cmd.index(flag) + 1], valor)
                    self.assertIn("--disable-slash-commands", cmd)
                    permissoes = json.loads(cmd[cmd.index("--settings") + 1])["permissions"]
                    self.assertIn("command(*)", permissoes["allow"])
                    for acao in ("importar", "indexar", "coletar-doem"):
                        regra = f"command(python -m leis {acao})"
                        self.assertIn(regra, permissoes["deny"])
                        self.assertNotIn(regra, permissoes["allow"])
                    self.assertEqual("--model" in cmd, modelo is not None)
                    if modelo:
                        self.assertEqual(cmd[cmd.index("--model") + 1], modelo)
                    self.assertEqual("--conversation" in cmd, sessao is not None)
                    if sessao:
                        self.assertEqual(cmd[cmd.index("--conversation") + 1], sessao)
                    prompts = [c[len("--print="):] for c in cmd if c.startswith("--print=")]
                    self.assertEqual(len(prompts), 1)
                    self.assertLessEqual(len(prompts[0]), 22000)
                    self.assertIn("Usuário: pergunta", prompts[0])

    def test_comando_agy_respeita_teto_utf16_com_aspas_e_suplementares(self):
        cargas = [
            ("aspas", '"' * 18000, "memória"),
            ("suplementares", "📜" * 18000, "memória"),
            ("barras_e_aspas", '\\"' * 12000, '"' * 10000),
            ("memoria_suplementar", "pergunta curta", "🏛️" * 15000),
        ]
        for nome, texto_usuario, memoria in cargas:
            for sessao in (None, "sessao-anterior"):
                with self.subTest(carga=nome, sessao=sessao):
                    conversa = {"mensagens": [
                        {"papel": "lia", "texto": "📜" * 10000},
                        {"papel": "usuario", "texto": texto_usuario}]}
                    if sessao:
                        conversa["sessoes"] = {"agy": sessao}
                    cmd, entrada = motores.comando_agente(
                        "agy", "agy.exe", conversa, memoria, modelo="modelo-agy")
                    self.assertIsNone(entrada)
                    linha = subprocess.list2cmdline(cmd)
                    unidades_utf16 = len(linha.encode("utf-16-le")) // 2
                    self.assertLessEqual(unidades_utf16, 28000)
                    prompt = next(c[len("--print="):] for c in cmd if c.startswith("--print="))
                    self.assertIn("Usuário: ", prompt)
                    if sessao is None:
                        self.assertTrue(prompt.startswith(motores.PROMPT_LIA))


class TestDescoberta(BaseTemporaria):
    def test_ollama_filtra_embeddings_ordena_e_verifica_motor(self):
        modelos = ["zeta", "gemma3:4b", "qwen2.5:7b", "llama3:8b", "qwen3:8b",
                   "deepseek:7b", "gemma2:2b", "nomic-embed-text:latest",
                   "mxbai-embed-large:latest", "bge-m3", "qwen3:8b"]
        self.fake(modelos=modelos)
        esperado = ["qwen3:8b", "qwen2.5:7b", "gemma3:4b", "gemma2:2b",
                    "llama3:8b", "deepseek:7b", "zeta"]
        with patch.object(motores, "executavel", return_value=None):
            item = next(m for m in motores.disponibilidade() if m["id"] == "ollama")
            self.assertEqual(motores.verificar_motor("ollama"), (True, None, None))
        self.assertTrue(item["disponivel"])
        self.assertEqual(item["modelos"], esperado)
        self.assertEqual(item["modelo_padrao"], esperado[0])
        self.assertEqual(local_llm.listar_modelos_ollama(), esperado)

    def test_manifests_offline_com_executavel_instalado(self):
        raiz = Path(os.environ["OLLAMA_MODELS"]) / "manifests" / "registry.ollama.ai" / "library"
        for modelo in ("gemma3/4b", "qwen3/8b", "qwen2.5/7b", "nomic-embed-text/latest",
                       "mxbai-embed-large/latest", "bge-m3/latest"):
            manifesto = raiz / modelo
            manifesto.parent.mkdir(parents=True, exist_ok=True)
            manifesto.write_text("{}", encoding="utf-8")
        with patch.object(local_llm, "urlopen", side_effect=URLError("parado")), patch.object(
            motores, "executavel", side_effect=lambda m: "ollama.exe" if m == "ollama" else None
        ):
            local = local_llm.disponibilidade_local("ollama", "ollama.exe")
            item = next(m for m in motores.disponibilidade() if m["id"] == "ollama")
            self.assertEqual(motores.verificar_motor("ollama"), (True, None, None))
            self.assertFalse(local_llm.disponibilidade_local("ollama")["disponivel"])
        self.assertEqual(item["modelos"], ["qwen3:8b", "qwen2.5:7b", "gemma3:4b"])
        self.assertEqual(item["modelo_padrao"], "qwen3:8b")
        self.assertTrue(local["disponivel"])

    def test_openai_models_autorizacao_e_modelo_configurado(self):
        pedidos = self.fake(modelos=["gemma3:4b", "bge-m3"])
        with patch.dict(os.environ, {"LIA_OPENAI_LOCAL_KEY": "chave-ficticia",
                                     "LIA_OPENAI_LOCAL_MODEL": "escolhido"}):
            item = local_llm.disponibilidade_local("openai_local")
            self.assertEqual(motores.verificar_motor("openai_local"), (True, None, None))
        self.assertTrue(item["disponivel"])
        self.assertEqual(item["modelos"], ["gemma3:4b", "escolhido"])
        self.assertEqual(item["modelo_padrao"], "escolhido")
        self.assertTrue(pedidos)
        for caminho, headers, _ in pedidos:
            self.assertEqual(caminho, "/v1/models")
            self.assertEqual(headers.get("Authorization"), "Bearer chave-ficticia")

    def test_verificar_motor_cli_busca_desconhecido_e_indisponivel(self):
        with patch.object(motores, "executavel", return_value="agy.exe"):
            self.assertEqual(motores.verificar_motor("agy"), (True, "agy.exe", None))
        with patch.object(motores, "executavel", return_value=None), patch.object(
            local_llm, "urlopen", side_effect=URLError("parado")
        ):
            self.assertEqual(motores.verificar_motor("busca"), (True, None, None))
            for motor in ("agy", "ollama", "openai_local", "inexistente"):
                with self.subTest(motor=motor):
                    ativo, caminho, detalhe = motores.verificar_motor(motor)
                    self.assertFalse(ativo)
                    self.assertIsNone(caminho)
                    self.assertTrue(detalhe)

    def test_garantir_ollama_recusa_host_remoto(self):
        with patch.object(local_llm, "_probe", return_value=(False, [])), patch.object(
            local_llm.subprocess, "Popen"
        ) as iniciar:
            self.assertFalse(local_llm.garantir_ollama_ativo(
                threading.Event(), "http://192.168.1.50:11434", "ollama.exe", timeout=0.1))
        iniciar.assert_not_called()

    def test_garantir_ollama_inicia_serve_em_loopback(self):
        url = "http://127.0.0.1:11434"
        with patch.object(local_llm, "_probe", side_effect=[(False, []), (True, ["qwen3:8b"])]), patch.object(
            local_llm.subprocess, "Popen"
        ) as iniciar:
            self.assertTrue(local_llm.garantir_ollama_ativo(
                threading.Event(), url, "ollama.exe", timeout=1))
        iniciar.assert_called_once()
        self.assertEqual(iniciar.call_args.args[0], ["ollama.exe", "serve"])
        self.assertEqual(iniciar.call_args.kwargs["env"]["OLLAMA_HOST"], url)

    def test_garantir_ollama_ja_ativo_e_cancelado_nao_inicia(self):
        self.fake()
        with patch.object(local_llm.subprocess, "Popen") as iniciar:
            self.assertTrue(local_llm.garantir_ollama_ativo(threading.Event()))
            cancelado = threading.Event()
            cancelado.set()
            self.assertFalse(local_llm.garantir_ollama_ativo(cancelado))
        iniciar.assert_not_called()


class TestExecucaoLocal(BaseTemporaria):
    def test_ollama_ferramentas_reais_ref_inteiro_dossie_e_raciocinio(self):
        ferramentas = [chamada("buscar_leis", {"consulta": "Mandato"}),
                       chamada("obter_norma", {"ref": 1, "artigo": "1"}),
                       chamada("gerar_dossie", {"tema": "Mandato", "formato": "md"})]

        def responder(h, corpo, numero):
            if numero <= 3:
                h.enviar(200, ollama_linhas({"tool_calls": [ferramentas[numero - 1]]}))
            else:
                h.enviar(200, ollama_linhas(
                    {"thinking": "raciocínio privado"}, {"thinking": "mais raciocínio"},
                    {"content": "<thi"}, {"content": "nk>segredo"},
                    {"content": "</th"}, {"content": "ink>Mandato "}, {"content": "confirmado."}))

        pedidos = self.fake(responder)
        eventos = self.executar()
        self.assertResposta(eventos, "Mandato confirmado.")
        self.assertEqual(eventos.count(("etapa", "Analisando a consulta…")), 1)
        self.assertEqual([v for t, v in eventos if t == "etapa" and v in (
            "Consultando a base de legislação…", "Lendo artigo integral…", "Gerando dossiê…")],
            ["Consultando a base de legislação…", "Lendo artigo integral…", "Gerando dossiê…"])
        corpos = [p[2] for p in pedidos if p[2] is not None]
        self.assertEqual(len(corpos), 4)
        self.assertEqual(corpos[0].get("options"), {"num_ctx": local_llm.NUM_CTX_OLLAMA_PADRAO})
        self.assertIs(corpos[0].get("think"), False)
        retornos = [m for m in corpos[-1]["messages"] if m["role"] == "tool"]
        self.assertEqual([m["tool_name"] for m in retornos],
                         ["buscar_leis", "obter_norma", "gerar_dossie"])
        self.assertEqual(json.loads(retornos[0]["content"])[0]["norma_id"], 1)
        norma_lida = json.loads(retornos[1]["content"])
        self.assertNotIn("texto", norma_lida["norma"])
        self.assertEqual(norma_lida["artigo"]["texto"],
                         "Mandato do prefeito: quatro anos.")
        arquivo = json.loads(retornos[2]["content"])["arquivos"][0]
        self.assertTrue((self.saidas / arquivo["nome"]).is_file())
        self.assertIn("Mandato", (self.saidas / arquivo["nome"]).read_text(encoding="utf-8"))
        texto = "".join(v for t, v in eventos if t in ("texto", "fim"))
        for privado in ("<think", "</think", "segredo", "raciocínio"):
            self.assertNotIn(privado, texto)

    def test_ollama_fallback_rag_injeta_artigo_real_sem_tools(self):
        def responder(h, corpo, numero):
            if numero == 1:
                h.enviar(400, ['{"error":"does not support tools"}'])
            else:
                h.enviar(200, ollama_linhas({"content": "Resposta baseada no índice."}))

        pedidos = self.fake(responder)
        eventos = self.executar()
        self.assertResposta(eventos, "Resposta baseada no índice.")
        corpos = [p[2] for p in pedidos if p[2] is not None]
        self.assertEqual(len(corpos), 2)
        self.assertIn("tools", corpos[0])
        self.assertNotIn("tools", corpos[1])
        sistema_rag = corpos[1]["messages"][0]
        self.assertEqual(sistema_rag["role"], "system")
        self.assertTrue(sistema_rag["content"].startswith(local_llm.PROMPT_LIA_RAG))
        self.assertNotIn("buscar_leis", sistema_rag["content"])
        contexto = corpos[1]["messages"][-1]
        self.assertEqual(contexto["role"], "user")
        self.assertIn("Dados reais da base", contexto["content"])
        dados = json.loads(contexto["content"].split("\n", 1)[1])
        resultados = [r for grupo in dados for r in grupo["resultados"]]
        self.assertTrue(resultados)
        self.assertEqual(resultados[0]["norma"]["id"], 1)
        self.assertEqual(resultados[0]["artigo"]["texto"], "Mandato do prefeito: quatro anos.")

    def test_consulta_rag_limpa_instrucoes_e_preserva_termos_juridicos(self):
        pergunta = (
            "O que a Lei Orgânica de Barra do Choça diz sobre o mandato do prefeito? "
            "Responda em 3 linhas citando o artigo."
        )
        consulta = local_llm._consulta_rag(pergunta)
        for termo in ("Lei", "Orgânica", "Barra", "Choça", "mandato", "prefeito"):
            self.assertIn(termo, consulta)
        consulta_lower = consulta.lower()
        for ruido in ("responda", "linhas", "citando", "artigo"):
            self.assertNotIn(ruido, consulta_lower)
        self.assertEqual(local_llm._consulta_rag("Mandato"), "Mandato")
        self.assertEqual(local_llm._consulta_rag("O que diz o artigo?"), "O que diz o artigo?")

    def test_openai_sse_tool_calls_fragmentados_e_historico_multiturno(self):
        def responder(h, corpo, numero):
            if numero == 1:
                linhas = openai_linhas(
                    {"tool_calls": [{"index": 0, "id": "call-1", "type": "function",
                        "function": {"name": "obter_", "arguments": '{"ref":'}}]},
                    {"tool_calls": [{"index": 0, "function": {
                        "name": "norma", "arguments": '1,"artigo":"1"}'}}]})
            else:
                linhas = openai_linhas({"content": "Mandato "}, {"content": "de quatro anos."})
            h.enviar(200, [": keepalive\n\n"] + linhas, "text/event-stream")

        pedidos = self.fake(responder)
        with patch.dict(os.environ, {"LIA_OPENAI_LOCAL_KEY": "chave-ficticia",
                                     "LIA_OPENAI_LOCAL_MODEL": "modelo-escolhido"}):
            eventos = self.executar("openai_local", None, [
                {"papel": "usuario", "texto": "Pergunta anterior"},
                {"papel": "lia", "texto": "Resposta anterior"},
                {"papel": "usuario", "texto": "Mandato"}])
        self.assertResposta(eventos, "Mandato de quatro anos.")
        posts = [p for p in pedidos if p[2] is not None]
        self.assertEqual(len(posts), 2)
        for caminho, headers, corpo in posts:
            self.assertEqual(caminho, "/v1/chat/completions")
            self.assertEqual(headers.get("Authorization"), "Bearer chave-ficticia")
            self.assertEqual(corpo["model"], "modelo-escolhido")
            self.assertTrue(corpo["stream"])
        historico = posts[0][2]["messages"][1:]
        self.assertEqual([m["role"] for m in historico], ["user", "assistant", "user"])
        self.assertEqual(historico[1]["content"], "Resposta anterior")
        mensagens = posts[1][2]["messages"]
        self.assertEqual(mensagens[-2]["tool_calls"][0]["function"]["name"], "obter_norma")
        self.assertEqual(mensagens[-1]["tool_call_id"], "call-1")
        self.assertEqual(json.loads(mensagens[-1]["content"])["artigo"]["texto"],
                         "Mandato do prefeito: quatro anos.")

    def test_stream_mais_de_70_linhas_com_pausa_do_consumidor_nao_trava(self):
        partes = [f"parte-{i} " for i in range(80)]

        def responder(h, corpo, numero):
            h.enviar(200, ollama_linhas(*({"content": p} for p in partes)))

        self.fake(responder)
        eventos = []

        def consumir():
            pausou = False
            for tipo, valor in local_llm.executar_local(
                "ollama", "qwen3:8b", self.db,
                {"mensagens": [{"papel": "usuario", "texto": "Mandato"}]},
                "", threading.Event(), saidas=self.saidas, lock_saidas=threading.RLock()
            ):
                eventos.append((tipo, valor))
                if tipo == "texto" and not pausou:
                    pausou = True
                    time.sleep(1.3)

        t = threading.Thread(target=consumir, daemon=True)
        t.start()
        t.join(timeout=6)
        self.assertFalse(t.is_alive(), "Consumidor travou após fila cheia e pausa > 1.2s")
        self.assertResposta(eventos, "".join(partes))

    def test_eof_prematuro_e_think_sem_fechamento_emitem_erro(self):
        casos = [
            ("ollama_eof", "ollama",
             ['{"message":{"content":"Parcial"},"done":false}\n'],
             "encerrou a conexão antes de concluir"),
            ("openai_eof", "openai_local",
             ['data: {"choices":[{"delta":{"content":"Parcial"},"finish_reason":null}]}\n\n'],
             "encerrou a conexão antes de concluir"),
            ("think_aberto_vazio", "ollama",
             ollama_linhas({"content": "<think>raciocínio sem fechar"}),
             "sem produzir resposta válida"),
            ("think_aberto_apos_texto", "ollama",
             ollama_linhas({"content": "Início <think>raciocínio truncado"}),
             "sem produzir resposta válida"),
        ]
        for nome, motor, linhas, trecho_erro in casos:
            with self.subTest(caso=nome):
                self.fake(lambda h, c, n, ls=linhas, m=motor: h.enviar(
                    200, ls, "text/event-stream" if m == "openai_local" else "application/x-ndjson"))
                eventos = self.executar(motor, "qwen3:8b")
                tipos = [t for t, _ in eventos]
                self.assertNotIn("fim", tipos)
                self.assertEqual(eventos[-1][0], "erro")
                self.assertIn(trecho_erro, eventos[-1][1])
                texto_emitido = "".join(v for t, v in eventos if t == "texto")
                self.assertNotIn("raciocínio", texto_emitido)

        # OpenAI-compatível que envia finish_reason preenchido sem [DONE] conclui normalmente.
        self.fake(lambda h, c, n: h.enviar(200, [
            'data: {"choices":[{"delta":{"content":"Concluído."},"finish_reason":"stop"}]}\n\n'
        ], "text/event-stream"))
        self.assertResposta(self.executar("openai_local", "qwen3:8b"), "Concluído.")

    def test_ollama_duas_chamadas_sem_index_em_chunks_separados(self):
        def responder(h, corpo, numero):
            if numero == 1:
                h.enviar(200, [
                    json.dumps({"message": {"tool_calls": [
                        chamada("buscar_leis", {"consulta": "Mandato"})]}, "done": False}) + "\n",
                    json.dumps({"message": {"tool_calls": [
                        chamada("obter_norma", {"ref": "1", "artigo": "1"})]}, "done": True}) + "\n",
                ])
            else:
                h.enviar(200, ollama_linhas({"content": "Duas ferramentas executadas."}))

        pedidos = self.fake(responder)
        eventos = self.executar()
        self.assertResposta(eventos, "Duas ferramentas executadas.")
        corpos = [p[2] for p in pedidos if p[2] is not None]
        self.assertEqual(len(corpos), 2)
        msgs = corpos[1]["messages"]
        assistente = next(m for m in msgs if m["role"] == "assistant")
        self.assertEqual([c["function"]["name"] for c in assistente["tool_calls"]],
                         ["buscar_leis", "obter_norma"])
        self.assertEqual(assistente["tool_calls"][0]["function"]["arguments"],
                         {"consulta": "Mandato"})
        self.assertEqual(assistente["tool_calls"][1]["function"]["arguments"],
                         {"ref": "1", "artigo": "1"})
        retornos = [m for m in msgs if m["role"] == "tool"]
        self.assertEqual([m["tool_name"] for m in retornos], ["buscar_leis", "obter_norma"])
        self.assertEqual(json.loads(retornos[0]["content"])[0]["norma_id"], 1)
        self.assertEqual(json.loads(retornos[1]["content"])["artigo"]["texto"],
                         "Mandato do prefeito: quatro anos.")

    def test_erros_http_contexto_404_500_nao_disparam_fallback_rag(self):
        falhas = [
            (400, '{"error":"maximum context length is 4096 tokens (including tools)"}', "HTTP 400"),
            (404, '{"error":"model \'tools-model\' not found"}', "HTTP 404"),
            (500, '{"error":"internal error: tool does not support tools"}', "HTTP 500"),
        ]
        for status, detalhe, esperado in falhas:
            with self.subTest(status=status):
                pedidos = self.fake(lambda h, c, n, s=status, d=detalhe: h.enviar(s, [d]))
                eventos = self.executar()
                posts = [p for p in pedidos if p[2] is not None]
                self.assertEqual(len(posts), 1, f"HTTP {status} não deveria acionar fallback RAG")
                self.assertNotIn("fim", [t for t, _ in eventos])
                self.assertEqual(eventos[-1][0], "erro")
                self.assertIn(esperado, eventos[-1][1])

        def responder_rag(h, corpo, numero):
            if numero == 1:
                h.enviar(400, ['{"error":"does not support tools"}'])
            else:
                h.enviar(200, ollama_linhas({"content": "Fallback RAG ok."}))

        pedidos_rag = self.fake(responder_rag)
        eventos_rag = self.executar()
        self.assertResposta(eventos_rag, "Fallback RAG ok.")
        posts_rag = [p for p in pedidos_rag if p[2] is not None]
        self.assertEqual(len(posts_rag), 2)
        self.assertIn("tools", posts_rag[0][2])
        self.assertNotIn("tools", posts_rag[1][2])


class TestModeloConversa(BaseTemporaria):
    def test_modelo_opcional_normalizado_persistido_e_removido(self):
        conversas = Conversas(self.pasta / "conversas")
        conversa = conversas.iniciar(None, "Mandato", "ollama", modelo=" qwen3:8b ")
        id_ = conversa["id"]
        self.assertEqual(conversas.obter(id_)["modelo"], "qwen3:8b")
        conversas.finalizar(id_, "ollama", None, "Resposta", [])
        self.assertEqual(conversas.obter(id_)["modelo"], "qwen3:8b")
        self.assertNotIn("modelo", conversas.iniciar(id_, "Outra", "busca"))
        self.assertNotIn("modelo", conversas.iniciar(None, "Oi", "agy", modelo="   "))


class TestServidorNovos(BaseTemporaria):
    def setUp(self):
        super().setUp()
        self.servidor = self.iniciar_http(Servidor(
            ("127.0.0.1", 0), db=self.db, conversas=self.pasta / "conversas",
            static=self.pasta, saidas=self.saidas, memoria=self.pasta / "memoria.md"))

    def requisicao(self, metodo, caminho, dados=None):
        with closing(HTTPConnection(*self.servidor.server_address, timeout=4)) as con:
            corpo = json.dumps(dados) if dados is not None else None
            con.request(metodo, caminho, corpo, {"Content-Type": "application/json"})
            with con.getresponse() as resposta:
                texto = resposta.read().decode("utf-8")
                tipo = resposta.getheader("Content-Type", "")
                return resposta.status, json.loads(texto) if tipo.startswith(
                    "application/json") else texto, tipo

    def chat(self, **dados):
        status, corpo, tipo = self.requisicao("POST", "/api/chat", dados)
        self.assertEqual(status, 200)
        self.assertTrue(tipo.startswith("text/event-stream"))
        return sse(corpo)

    def test_agy_prompt_stdin_none_sessao_e_arquivo_novo(self):
        self.saidas.mkdir()
        (self.saidas / "anterior.md").write_text("Anterior", encoding="utf-8")
        registros = [{"event": "init", "conversation_id": "sessao-agy"},
                     {"event": "result", "result": {"status": "SUCCESS", "response": "Resposta"}}]
        programa = (
            "import sys\nfrom pathlib import Path\n"
            "assert sys.stdin.read() == ''\n"
            "Path(sys.argv[1]).write_text('Dossiê novo', encoding='utf-8')\n"
            + "\n".join(f"print({json.dumps(r, ensure_ascii=True)!r}, flush=True)" for r in registros))
        cmd = [sys.executable, "-u", "-c", programa, str(self.saidas / "novo.md")]
        with patch.object(motores, "executavel", return_value=sys.executable), patch.object(
            motores, "comando_agente", return_value=(cmd, None)
        ) as comando:
            eventos = self.chat(mensagem="Gerar dossiê", motor="agy", modelo="modelo-agy")
        self.assertEqual(eventos[0][0], "inicio")
        self.assertEqual(eventos[-1], ("fim", {"texto": "Resposta", "arquivos": [
            {"nome": "novo.md", "url": "/api/arquivo/novo.md"}]}))
        self.assertEqual(comando.call_args.kwargs["modelo"], "modelo-agy")
        id_ = eventos[0][1]["conversa_id"]
        self.assertEqual(self.servidor.conversas.obter(id_)["sessoes"], {"agy": "sessao-agy"})
        self.assertEqual(self.requisicao("GET", "/api/arquivo/novo.md")[:2], (200, "Dossiê novo"))

    def test_ollama_sse_dossie_modelo_memoria_e_troca_para_busca(self):
        def responder(h, corpo, numero):
            if numero == 1:
                mensagem = {"tool_calls": [chamada("gerar_dossie", {
                    "tema": "Mandato", "formato": "md"})]}
            else:
                mensagem = {"content": "Dossiê gerado."}
            h.enviar(200, ollama_linhas(mensagem))

        pedidos = self.fake(responder)
        eventos = self.chat(mensagem="Mandato", motor="ollama", modelo="qwen3:8b")
        nomes = [t for t, _ in eventos]
        self.assertEqual(nomes[0], "inicio")
        self.assertEqual(nomes[-1], "fim")
        self.assertNotIn("erro", nomes)
        self.assertIn("etapa", nomes)
        self.assertIn("texto", nomes)
        fim = eventos[-1][1]
        self.assertEqual(fim["texto"], "Dossiê gerado.")
        self.assertEqual(len(fim["arquivos"]), 1)
        arquivo = fim["arquivos"][0]
        self.assertTrue((self.saidas / arquivo["nome"]).is_file())
        self.assertEqual(self.requisicao("GET", arquivo["url"])[0], 200)
        self.assertTrue(all(p[2]["model"] == "qwen3:8b" for p in pedidos if p[2]))
        id_ = eventos[0][1]["conversa_id"]
        status, conversa, _ = self.requisicao("GET", "/api/conversas/" + id_)
        self.assertEqual(status, 200)
        self.assertEqual(conversa["modelo"], "qwen3:8b")
        self.assertEqual(conversa["mensagens"][-1]["texto"], "Dossiê gerado.")
        self.assertIn("ollama:qwen3:8b · Mandato", self.servidor.memoria.read_text(encoding="utf-8"))
        novos = self.chat(mensagem="Mandato", motor="busca", conversa_id=id_)
        self.assertEqual(novos[-1][0], "fim")
        conversa = self.requisicao("GET", "/api/conversas/" + id_)[1]
        self.assertNotIn("modelo", conversa)
        self.assertNotIn("modelo", self.servidor.conversas.obter(id_))
        self.assertEqual(conversa["motor"], "busca")

    def test_openai_local_indisponivel_emite_erro_sse_claro(self):
        with patch.object(local_llm, "urlopen", side_effect=URLError("servidor parado")):
            eventos = self.chat(mensagem="Mandato", motor="openai_local")
        self.assertEqual([t for t, _ in eventos], ["inicio", "erro"])
        self.assertIn("Servidor local indisponível", eventos[-1][1]["mensagem"])

    def test_cancelar_stream_local_lento_encerra_rapidamente(self):
        entrou = threading.Event()
        liberar = threading.Event()

        def responder(h, corpo, numero):
            h.send_response(200)
            h.send_header("Content-Type", "application/x-ndjson")
            h.end_headers()
            h.wfile.write(b'{"message":{"content":"Iniciada"},"done":false}\n')
            h.wfile.flush()
            entrou.set()
            liberar.wait(10)

        self.fake(responder)
        self.addCleanup(liberar.set)
        with closing(HTTPConnection(*self.servidor.server_address, timeout=4)) as con:
            con.request("POST", "/api/chat", json.dumps({
                "mensagem": "Mandato", "motor": "ollama", "modelo": "qwen3:8b"}))
            with con.getresponse() as resposta:
                self.assertEqual(resposta.status, 200)
                self.assertEqual(resposta.readline(), b"event: inicio\n")
                id_ = json.loads(resposta.readline()[6:])["conversa_id"]
                resposta.readline()
                self.assertTrue(entrou.wait(3), "Requisição não chegou ao modelo local")
                # Consome até texto para provar que o cancelamento interrompe o read
                # da resposta HTTP já ativa, e não apenas a preparação da consulta.
                while True:
                    linha = resposta.readline()
                    self.assertTrue(linha, "Stream terminou antes de transmitir texto")
                    if linha == b"event: texto\n":
                        self.assertEqual(json.loads(resposta.readline()[6:])["delta"], "Iniciada")
                        resposta.readline()
                        break
                chat = self.servidor.chats[id_]
                inicio = time.monotonic()
                try:
                    try:
                        cancelamento = self.requisicao("POST", "/api/chat/cancelar", {
                            "conversa_id": id_})
                    except TimeoutError:
                        self.fail("POST /api/chat/cancelar bloqueou com o stream local ativo "
                                  "(timeout de 4 segundos)")
                    self.assertEqual(cancelamento[:2], (200, {"ok": True}))
                    restantes = sse(resposta.read().decode("utf-8"))
                    self.assertLess(time.monotonic() - inicio, 3)
                    self.assertEqual([t for t, _ in restantes], ["erro"])
                    self.assertIn("cancelad", restantes[-1][1]["mensagem"].lower())
                    self.assertTrue(chat.cancelado.is_set())
                    prazo = time.monotonic() + 1
                    while id_ in self.servidor.chats and time.monotonic() < prazo:
                        threading.Event().wait(0.01)
                    self.assertNotIn(id_, self.servidor.chats)
                finally:
                    liberar.set()
                    chat.cancelar()

    def test_cancelar_antes_dos_cabecalhos_http_encerra_em_menos_de_2s(self):
        entrou = threading.Event()
        liberar = threading.Event()

        def responder(h, corpo, numero):
            entrou.set()
            liberar.wait(10)
            h.enviar(200, ollama_linhas({"content": "Tarde demais."}))

        self.fake(responder)
        self.addCleanup(liberar.set)
        with closing(HTTPConnection(*self.servidor.server_address, timeout=4)) as con:
            con.request("POST", "/api/chat", json.dumps({
                "mensagem": "Mandato", "motor": "ollama", "modelo": "qwen3:8b"}))
            with con.getresponse() as resposta:
                self.assertEqual(resposta.status, 200)
                self.assertEqual(resposta.readline(), b"event: inicio\n")
                id_ = json.loads(resposta.readline()[6:])["conversa_id"]
                resposta.readline()
                self.assertTrue(entrou.wait(3), "Requisição POST não chegou ao servidor fake")
                chat = self.servidor.chats[id_]
                inicio = time.monotonic()
                try:
                    cancelamento = self.requisicao("POST", "/api/chat/cancelar", {
                        "conversa_id": id_})
                    self.assertEqual(cancelamento[:2], (200, {"ok": True}))
                    restantes = sse(resposta.read().decode("utf-8"))
                    duracao = time.monotonic() - inicio
                    self.assertLess(duracao, 2.0)
                    self.assertEqual(restantes[-1][0], "erro")
                    self.assertIn("cancelad", restantes[-1][1]["mensagem"].lower())
                finally:
                    liberar.set()
                    chat.cancelar()


if __name__ == "__main__":
    unittest.main()
