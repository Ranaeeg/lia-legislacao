import json
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path

from leis import config
from leis.app import memoria
from leis.app.motores import comando_agente, eventos_claude, eventos_codex
from leis.app.servidor import Servidor


class TestApp(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pasta = Path(tmp.name)
        db = pasta / "leis.db"
        with closing(sqlite3.connect(db)) as con, con:
            con.executescript(config.SCHEMA.read_text(encoding="utf-8"))
            con.execute("""
                INSERT INTO normas (id, caminho, raiz, esfera, uf, municipio, municipio_slug,
                    tipo_slug, titulo, fonte, texto, sha256, indexado_em)
                VALUES (1, 'lei.md', 'extra', 'municipal', 'BA', 'Barra do Choça', ?,
                    'lei-organica', 'Lei Orgânica', 'https://example.org/lei', 'Mandato', 'x', '2026')
                """, (config.MUNICIPIO_FOCO,))
            con.execute("""
                INSERT INTO dispositivos (norma_id, ordem, rotulo, artigo, texto)
                VALUES (1, 1, 'Art. 1º', '1', 'Mandato do prefeito.')
                """)
            con.execute("INSERT INTO meta VALUES ('indexado_em', '2026')")
        static = pasta / "static"
        static.mkdir()
        (static / "index.html").write_text("LIA", encoding="utf-8")
        self.servidor = Servidor(("127.0.0.1", 0), db=db, conversas=pasta / "conversas",
                                 static=static, saidas=pasta / "saidas",
                                 memoria=pasta / "memoria.md")
        self.addCleanup(self.servidor.server_close)
        self.thread = threading.Thread(target=self.servidor.serve_forever, daemon=True,
                                       kwargs={"poll_interval": 0.01})
        self.thread.start()
        self.addCleanup(self.thread.join)
        self.addCleanup(self.servidor.shutdown)

    def requisicao(self, metodo, caminho, dados=None):
        with closing(HTTPConnection(*self.servidor.server_address, timeout=10)) as con:
            corpo = json.dumps(dados) if dados is not None else None
            con.request(metodo, caminho, corpo, {"Content-Type": "application/json"})
            resposta = con.getresponse()
            conteudo = resposta.read().decode("utf-8")
            tipo = resposta.getheader("Content-Type")
            return resposta.status, json.loads(conteudo) if tipo.startswith(
                "application/json") else conteudo, tipo

    def test_status_e_busca_leem_indice(self):
        status, dados, _ = self.requisicao("GET", "/api/status")
        self.assertEqual(status, 200)
        self.assertEqual(dados["base"]["barra_do_choca"], 1)
        self.assertEqual(dados["base"]["atualizado_em"], "2026")
        status, dados, _ = self.requisicao("POST", "/api/buscar", {"consulta": "mandato"})
        self.assertEqual(status, 200)
        self.assertEqual(dados["resultados"][0]["norma_id"], 1)
        self.assertEqual(self.requisicao("POST", "/api/buscar", {"consulta": True})[0], 400)

    def test_norma_por_id_referencia_e_artigo(self):
        for query in ("id=1", "ref=lei%20organica&artigo=1"):
            status, dados, _ = self.requisicao("GET", f"/api/norma?{query}")
            self.assertEqual(status, 200)
            self.assertEqual(dados["dispositivos"][0]["artigo"], "1")
        self.assertEqual(self.requisicao("GET", "/api/norma?id=1&artigo=2")[0], 404)

    def test_chat_busca_em_sse_e_persiste_conversa_editavel(self):
        status, dados, tipo = self.requisicao("POST", "/api/chat", {
            "mensagem": "Mandato do prefeito", "motor": "busca",
        })
        self.assertEqual(status, 200)
        self.assertEqual(tipo.split(";")[0], "text/event-stream")
        eventos = []
        for bloco in dados.strip().split("\n\n"):
            evento, dado = bloco.splitlines()
            eventos.append((evento.removeprefix("event: "), json.loads(dado.removeprefix("data: "))))
        self.assertEqual(eventos[0][0], "inicio")
        self.assertEqual(eventos[-1][0], "fim")
        texto = "".join(dado["delta"] for evento, dado in eventos if evento == "texto")
        self.assertIn("norma://1?artigo=1", texto)
        self.assertIn("Texto integral", texto)
        self.assertIn("Mandato do prefeito.", texto)
        self.assertEqual(eventos[-1][1]["texto"], texto)
        id_ = eventos[0][1]["conversa_id"]
        caminho = f"/api/conversas/{id_}"
        self.assertEqual(self.requisicao("GET", "/api/conversas")[1][0]["id"], id_)
        self.assertEqual(self.requisicao("PATCH", caminho, {"titulo": "Mandato"})[0], 200)
        dados = self.requisicao("GET", caminho)[1]
        self.assertEqual(dados["titulo"], "Mandato")
        self.assertEqual([m["papel"] for m in dados["mensagens"]], ["usuario", "lia"])
        self.assertEqual(self.requisicao("DELETE", caminho)[0], 200)
        self.assertEqual(self.requisicao("GET", caminho)[0], 404)

    def test_arquivos_servidos_e_traversal_bloqueado(self):
        self.assertEqual(self.requisicao("GET", "/")[:2], (200, "LIA"))
        for prefixo in ("/static/", "/api/arquivo/"):
            for nome in ("../leis.db", "%2e%2e%2fleis.db", "..%5cleis.db", "%00"):
                self.assertIn(self.requisicao("GET", prefixo + nome)[0], (400, 404))

    def test_dossie_com_download(self):
        status, dados, _ = self.requisicao("POST", "/api/dossie", {
            "tema": "Mandato", "formato": "md",
        })
        self.assertEqual(status, 200)
        status, conteudo, _ = self.requisicao("GET", dados["arquivos"][0]["url"])
        self.assertEqual(status, 200)
        self.assertIn("Mandato", conteudo)

    def test_ficha_com_download_e_referencia(self):
        for ref in ("1", "lei organica"):
            status, dados, _ = self.requisicao("POST", "/api/ficha", {"ref": ref, "formato": "md"})
            self.assertEqual(status, 200)
            self.assertIn("_ficha-", dados["arquivos"][0]["nome"])
            status, conteudo, _ = self.requisicao("GET", dados["arquivos"][0]["url"])
            self.assertEqual(status, 200)
            self.assertIn("Mandato do prefeito", conteudo)
        self.assertEqual(self.requisicao("POST", "/api/ficha",
                                         {"ref": "lei 999/2050", "formato": "md"})[0], 404)

    def test_exportar_conversa_em_markdown(self):
        self.requisicao("POST", "/api/chat", {"mensagem": "Mandato", "motor": "busca"})
        id_ = self.requisicao("GET", "/api/conversas")[1][0]["id"]
        with closing(HTTPConnection(*self.servidor.server_address, timeout=10)) as con:
            con.request("GET", f"/api/conversas/{id_}/exportar")
            resposta = con.getresponse()
            corpo = resposta.read().decode("utf-8")
            self.assertEqual(resposta.status, 200)
            self.assertIn("text/markdown", resposta.getheader("Content-Type"))
            self.assertIn("attachment", resposta.getheader("Content-Disposition"))
        self.assertIn("**Você**", corpo)
        self.assertIn("**Lia**", corpo)
        self.assertIn("Mandato", corpo)
        self.assertEqual(self.requisicao("GET", "/api/conversas/x/exportar")[0], 404)

    def test_cabecalho_cache_no_cache(self):
        with closing(HTTPConnection(*self.servidor.server_address, timeout=10)) as con:
            for caminho in ("/api/status", "/"):
                con.request("GET", caminho)
                resposta = con.getresponse()
                resposta.read()
                self.assertEqual(resposta.getheader("Cache-Control"), "no-cache")

    def test_chat_entrega_arquivo_e_salva_sessao_do_motor(self):
        saidas = self.servidor.saidas
        saidas.mkdir()
        (saidas / "anterior.md").write_text("Já existia", encoding="utf-8")
        programa = (
            "from pathlib import Path\n"
            "from sys import argv, stdin\n"
            "stdin.read()\n"
            "Path(argv[1]).write_text('Dossie', encoding='utf-8')\n"
            "print('{\"type\":\"system\",\"subtype\":\"init\",\"session_id\":\"sessao-teste\"}')\n"
            "print('{\"type\":\"result\",\"result\":\"Resposta\"}')\n"
        )
        comando = [sys.executable, "-u", "-c", programa, str(saidas / "novo.md")]
        with patch("leis.app.motores.executavel", return_value=sys.executable), patch(
            "leis.app.motores.comando_agente", return_value=(comando, "x"),
        ):
            status, corpo, _ = self.requisicao("POST", "/api/chat", {
                "mensagem": "Gerar dossiê", "motor": "claude",
            })
        self.assertEqual(status, 200)
        eventos = [json.loads(bloco.splitlines()[1][len("data: "):])
                   for bloco in corpo.strip().split("\n\n")]
        self.assertEqual(eventos[-1], {
            "texto": "Resposta", "arquivos": [{"nome": "novo.md", "url": "/api/arquivo/novo.md"}],
        })
        id_ = eventos[0]["conversa_id"]
        conversa = self.servidor.conversas.obter(id_)
        self.assertEqual(conversa["sessoes"], {"claude": "sessao-teste"})
        self.assertEqual(self.requisicao("GET", "/api/arquivo/novo.md")[:2], (200, "Dossie"))

    def test_chat_grava_memoria_e_oculta_marcador(self):
        programa = (
            "from sys import stdin\n"
            "stdin.read()\n"
            "print('{\"type\":\"result\",\"result\":\"Resposta\\\\n"
            "<!--lia:memoria preferencia: Gosta de exemplos-->\"}')\n"
        )
        with patch("leis.app.motores.executavel", return_value=sys.executable), patch(
            "leis.app.motores.comando_agente", return_value=([sys.executable, "-u", "-c", programa], "x"),
        ):
            status, corpo, _ = self.requisicao("POST", "/api/chat", {"mensagem": "Oi", "motor": "claude"})
        self.assertEqual(status, 200)
        fim = json.loads(corpo.strip().split("\n\n")[-1].splitlines()[1][len("data: "):])
        self.assertEqual(fim["texto"], "Resposta")
        nota = self.servidor.memoria.read_text(encoding="utf-8")
        self.assertIn("- Gosta de exemplos", nota)
        self.assertIn("claude · Oi", nota)

    def test_cancelar_chat_encerra_cli_pela_rota_http(self):
        self._verificar_interrupcao_chat(cancelar=True)

    def test_desconectar_cliente_encerra_cli_silencioso(self):
        self._verificar_interrupcao_chat(cancelar=False)

    def _verificar_interrupcao_chat(self, cancelar):
        programa = (
            "import json, sys, time\n"
            "sys.stdin.read()\n"
            "print(json.dumps({'type':'assistant','message':{'content':["
            "{'type':'text','text':'Iniciada'}]}}), flush=True)\n"
            "time.sleep(60)\n"
        )
        with patch("leis.app.motores.executavel", return_value=sys.executable), patch(
            "leis.app.motores.comando_agente", return_value=([sys.executable, "-u", "-c", programa], "x"),
        ), closing(HTTPConnection(*self.servidor.server_address, timeout=10)) as con:
            con.request("POST", "/api/chat", json.dumps({"mensagem": "Teste", "motor": "claude"}))
            with con.getresponse() as resposta:
                self.assertEqual(resposta.readline(), b"event: inicio\n")
                id_ = json.loads(resposta.readline()[len(b"data: "):])["conversa_id"]
                self.assertEqual(resposta.readline(), b"\n")
                self.assertEqual(resposta.readline(), b"event: texto\n")
                resposta.readline()
                resposta.readline()
                chat = self.servidor.chats[id_]
                processo = chat.processo
                try:
                    if cancelar:
                        self.assertEqual(self.requisicao("POST", "/api/chat/cancelar",
                                                        {"conversa_id": id_})[0], 200)
                        self.assertIn(b"event: erro", resposta.read())
                    else:
                        resposta.close()
                        con.close()
                    self.assertNotEqual(processo.wait(timeout=10), 0)
                finally:
                    chat.cancelar()


class TestEventos(unittest.TestCase):
    def test_claude_delimitacao_e_sem_duplicacao(self):
        registros = [
            {"type": "system", "subtype": "init", "session_id": "sessao"},
            {"type": "stream_event", "event": {"type": "content_block_start", "index": 0,
                "content_block": {"type": "tool_use", "name": "Bash", "id": "tool", "input": {}}}},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "tool",
                "name": "Bash", "input": {"command": 'python -m leis buscar "x" --municipio barra-do-choca'}}]}},
            {"type": "stream_event", "event": {"type": "content_block_delta",
                "delta": {"type": "text_delta", "text": "Olá"}}},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "Olá"}]}},
            {"type": "result", "result": "Olá"},
        ]
        self.assertEqual(list(eventos_claude(map(json.dumps, registros))), [
            ("sessao", "sessao"), ("etapa", "Buscando “x” em Barra do Choça…"),
            ("texto", "Olá"), ("fim", "Olá"),
        ])

    def test_claude_sem_deltas_e_com_falha(self):
        for linhas in (
            ['{"type":"result","result":"Olá"}'],
            ['{"type":"assistant","message":{"content":[{"type":"text","text":"Olá"}]}}',
             '{"type":"result","result":"Olá"}'],
        ):
            self.assertEqual(list(eventos_claude(linhas)), [("texto", "Olá"), ("fim", "Olá")])
        self.assertEqual(list(eventos_claude(['{"type":"result","is_error":true}']))[-1][0], "erro")

    def test_codex_comando_mensagem_e_thread(self):
        eventos = list(eventos_codex([
            '{"type":"thread.started","thread_id":"thread"}',
            '{"type":"item.started","item":{"type":"command_execution","command":"python -m leis norma 34 --artigo 1"}}',
            '{"type":"item.completed","item":{"type":"agent_message","text":"Resposta"}}',
            '{"type":"turn.completed"}',
        ]))
        self.assertEqual(eventos, [("sessao", "thread"), ("etapa", "Lendo norma 34, art. 1…"),
                                   ("texto", "Resposta\n\n"), ("fim", "Resposta")])

class TestMemoria(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.nota = Path(tmp.name) / "LIA - Memória.md"

    def test_extrai_marcadores_e_recusa_sensivel_ou_desconhecido(self):
        texto, notas = memoria.extrair(
            "Resposta.\n\n<!--lia:memoria preferencia: Prefere respostas curtas-->\n"
            "<!--lia:memoria contexto: CPF 123.456.789-00-->\n<!--lia:memoria outra: x-->")
        self.assertEqual(texto, "Resposta.")
        self.assertEqual(notas, [("preferencia", "Prefere respostas curtas")])

    def test_registra_sem_duplicar_e_entra_no_prompt(self):
        self.assertEqual(memoria.registrar(self.nota, [("preferencia", "Prefere tabelas")]), 1)
        self.assertEqual(memoria.registrar(self.nota, [("preferencia", "prefere tabelas")]), 0)
        memoria.registrar(self.nota, [("licao", "Citar a Lei Orgânica primeiro")])
        memoria.registrar_uso(self.nota, "claude", "Licença prêmio")
        texto = self.nota.read_text(encoding="utf-8")
        self.assertIn("## Preferências\n\n- Prefere tabelas\n\n## Contexto", texto)
        self.assertIn("- Citar a Lei Orgânica primeiro", texto)
        prompt = memoria.para_prompt(self.nota)
        self.assertIn("- Prefere tabelas", prompt)
        self.assertIn("claude · Licença prêmio", prompt)
        comando, _ = comando_agente("claude", "claude", {"mensagens": [{"texto": "oi"}]}, prompt)
        self.assertIn("- Prefere tabelas", comando[comando.index("--append-system-prompt") + 1])

    def test_limite_por_secao_descarta_os_mais_antigos(self):
        for i in range(memoria.MAX_HISTORICO + 3):
            memoria.registrar_uso(self.nota, "busca", f"consulta {i}")
        itens = memoria._secoes(self.nota.read_text(encoding="utf-8"))[memoria.HISTORICO]
        self.assertEqual(len(itens), memoria.MAX_HISTORICO)
        self.assertTrue(itens[-1].endswith("consulta 32"))


class TestOciosidade(unittest.TestCase):
    def servidor(self, **opcoes):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pasta = Path(tmp.name)
        servidor = Servidor(("127.0.0.1", 0), db=pasta / "leis.db", conversas=pasta / "conversas",
                            static=pasta, saidas=pasta / "saidas", memoria=pasta / "m.md",
                            **opcoes)
        self.addCleanup(servidor.server_close)
        thread = threading.Thread(target=servidor.serve_forever, daemon=True,
                                  kwargs={"poll_interval": 0.01})
        thread.start()
        return servidor, thread

    def post(self, servidor, caminho, cabecalhos=None):
        with closing(HTTPConnection(*servidor.server_address, timeout=5)) as con:
            con.request("POST", caminho, None, cabecalhos or {})
            resposta = con.getresponse()
            resposta.read()
            return resposta.status

    def vigiar(self, servidor):
        vigia = threading.Thread(target=servidor.vigiar_ociosidade, args=(0.02,), daemon=True)
        vigia.start()
        return vigia

    def test_servidor_ocioso_desliga_sozinho(self):
        servidor, thread = self.servidor(ocioso=0.2)
        self.vigiar(servidor)
        thread.join(5)
        self.assertFalse(thread.is_alive())

    def test_chat_em_andamento_impede_desligamento(self):
        servidor, thread = self.servidor(ocioso=0.1)
        with servidor.conversas.lock:
            servidor.chats["c1"] = object()
        self.vigiar(servidor)
        thread.join(0.6)
        self.assertTrue(thread.is_alive())
        with servidor.conversas.lock:
            servidor.chats.clear()
        thread.join(5)
        self.assertFalse(thread.is_alive())

    def test_presenca_reinicia_contagem_com_relogio_injetado(self):
        agora = [0.0]
        servidor, thread = self.servidor(ocioso=180, relogio=lambda: agora[0])
        self.addCleanup(thread.join)
        self.addCleanup(servidor.shutdown)
        agora[0] = 170.0
        self.assertEqual(servidor.ocioso_ha(), 170.0)
        self.assertEqual(self.post(servidor, "/api/presenca"), 200)
        agora[0] = 200.0
        self.assertEqual(servidor.ocioso_ha(), 30.0)
        servidor.registrar_atividade(1)
        agora[0] = 999.0
        self.assertEqual(servidor.ocioso_ha(), 0.0)

    def test_presenca_rejeita_origem_externa_e_metodo_errado(self):
        servidor, thread = self.servidor()
        self.addCleanup(thread.join)
        self.addCleanup(servidor.shutdown)
        self.assertEqual(self.post(servidor, "/api/presenca",
                                   {"Origin": "https://evil.example"}), 403)
        with closing(HTTPConnection(*servidor.server_address, timeout=5)) as con:
            con.request("GET", "/api/presenca")
            self.assertEqual(con.getresponse().status, 404)

    def test_sem_ociosidade_vigia_nao_desliga(self):
        servidor, thread = self.servidor()
        self.addCleanup(thread.join)
        self.addCleanup(servidor.shutdown)
        vigia = self.vigiar(servidor)
        vigia.join(1)
        self.assertFalse(vigia.is_alive())
        self.assertTrue(thread.is_alive())


class TestModosDeInicio(unittest.TestCase):
    def iniciar(self, argv, ambiente=None):
        from leis.app import servidor as modulo
        with patch.dict("os.environ", ambiente or {}, clear=False), \
                patch.object(modulo, "_url_ativa", return_value=None), \
                patch.object(modulo, "_iniciar_em_segundo_plano",
                             return_value="http://127.0.0.1:1") as iniciar, \
                patch.object(modulo, "_abrir_navegador"), patch("builtins.print"):
            self.assertEqual(modulo.main(argv), 0)
        return iniciar.call_args.args

    def test_atalho_padrao_ativa_ociosidade(self):
        self.assertEqual(self.iniciar([], {"LIA_OCIOSO_MIN": ""}), (8765, 3.0))
        self.assertEqual(self.iniciar([], {"LIA_OCIOSO_MIN": "0.5"}), (8765, 0.5))

    def test_sem_janela_nao_usa_ociosidade(self):
        self.assertEqual(self.iniciar(["--sem-janela"], {"LIA_OCIOSO_MIN": "1"}), (8765, None))

    def test_ociosidade_invalida_falha_cedo(self):
        with self.assertRaises(SystemExit), patch("sys.stderr"):
            self.iniciar([], {"LIA_OCIOSO_MIN": "abc"})
