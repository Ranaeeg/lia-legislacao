"""Execução dos motores e tradução de JSONL em eventos da LIA."""
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
from urllib.parse import quote

from leis import busca, config
from leis.processos import SEM_JANELA


PROMPT_LIA = f"""Você é a LIA, assistente jurídica de Barra do Choça (BA).
Responda em português do Brasil e Markdown, com tom acolhedor, direto e preciso.
Use exclusivamente o índice de legislação para fundamentar a resposta. O banco é somente
leitura. Não execute importações, indexações ou comandos alheios à pesquisa.

1. Identifique o tema e formule de duas a cinco consultas com termos técnicos e sinônimos.
   Comece com `python -m leis buscar "termos" --municipio {config.MUNICIPIO_FOCO} --json`.
   Depois consulte `python -m leis buscar "termos" --esfera estadual --json` (Bahia)
   e `python -m leis buscar "termos" --esfera federal --json` (inclui a Constituição).
2. Use o campo norma_id da busca e leia o artigo integral antes de citar:
   `python -m leis norma <id> --artigo N --json`. Nunca cite só pelo trecho dos resultados.
3. Explique a regra geral, as exceções e a hierarquia e competência aplicáveis (inclusive
   o art. 30 da Constituição Federal em matéria de interesse local). Cite norma, artigo,
   parágrafo e inciso pertinentes com links Markdown como
   `[Lei 8.112/1990, art. 91](norma://123?artigo=91)`, usando o ID real retornado pela base.
   Junte o link oficial do campo fonte quando houver.
4. Se faltar uma norma ou informação, diga "não consta na base" e indique onde obtê-la.
   Nunca invente conteúdo, numeração, ID, URL ou vigência. A vigência pode ser desconhecida
   nas normas municipais. Nos textos do DOEM extraídos por OCR, avise sobre possíveis erros
   de transcrição e indique a conferência no PDF original antes de uma citação literal.
5. Para pedidos de arquivo ou resumo em arquivo, execute
   `python -m leis dossie "tema" --consulta "sinônimo" --formato ambos`.
   Apresente a análise jurídica junto ao resultado e use links Markdown para baixar os arquivos
   realmente gerados, no formato `[Dossiê](/api/arquivo/<nome>)`.
   Se o comando falhar ou a execução estiver em modo somente leitura, informe a falha."""

NOMES = {
    "claude": "Claude (análise completa)",
    "codex": "Codex (análise completa)",
    "agy": "Antigravity (análise completa)",
    "ollama": "Ollama (local)",
    "openai_local": "Servidor local (LM Studio / llama.cpp)",
    "busca": "Busca direta (sem IA)",
}
MOTORES_CLI = ("claude", "codex", "agy")
MOTORES_LOCAIS = ("ollama", "openai_local")
MOTORES_COM_ARQUIVOS = ("claude", "agy", "ollama", "openai_local")


def pode_gerar_arquivos(motor) -> bool:
    return motor in MOTORES_COM_ARQUIVOS


GRUPOS_BUSCA = (
    (config.MUNICIPIO_FOCO_NOME, {"esfera": "municipal", "municipio": config.MUNICIPIO_FOCO}),
    ("Bahia", {"esfera": "estadual", "uf": config.UF_FOCO}),
    ("Federal", {"esfera": "federal"}),
)
LIMITE_GRUPO = 5
LIMITE_HISTORICO = 12
MAX_CARACTERES_HISTORICO = 12000
MAX_CMD_UTF16_AGY = 28000
MAX_ARTIGO_INTEGRAL = 2500
FALHA_AGENTE = "O motor encerrou sem concluir a resposta."
ETAPA_CONSULTA = "Consultando a base de legislação…"
SEM_OCORRENCIAS = "Nenhuma ocorrência para esta consulta."
_COMANDO_LEIS = re.compile(r"\bpython(?:\.exe)?\s+-m\s+leis\s+(buscar|norma|dossie)\b(.*)")
_ARGUMENTOS = re.compile(r'''"([^"]*)"|'([^']*)'|([^\s"']+)''')
_ESCOPO = {
    "federal": "na legislação federal",
    "estadual": "na legislação estadual da Bahia",
    "municipal": "na legislação municipal",
}
_SEM_JANELA = SEM_JANELA


def executavel(motor):
    caminho = shutil.which(motor)
    if not caminho and os.name == "nt" and motor in ("agy", "ollama"):
        local = os.environ.get("LOCALAPPDATA")
        if local:
            relativo = ("agy/bin/agy.exe" if motor == "agy"
                        else "Programs/Ollama/ollama.exe")
            candidato = Path(local) / relativo
            if candidato.is_file():
                return str(candidato)
    if caminho or motor != "codex" or os.name != "nt":
        return caminho
    # O desktop pode instalar o CLI standalone sem colocá-lo no PATH.
    pasta = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
    candidatos = (pasta / "packages" / "standalone" / "releases").glob("*/bin/codex.exe")
    return next((str(p) for p in sorted(candidatos, key=lambda p: p.stat().st_mtime,
                                        reverse=True)), None)


def disponibilidade() -> list[dict]:
    from . import local_llm

    with ThreadPoolExecutor(max_workers=len(MOTORES_LOCAIS)) as pool:
        locais = {
            motor: pool.submit(local_llm.disponibilidade_local, motor,
                               executavel(motor) if motor == "ollama" else None)
            for motor in MOTORES_LOCAIS
        }
        info_locais = {motor: fut.result() for motor, fut in locais.items()}

    motores = []
    for motor, nome in NOMES.items():
        item = {"id": motor, "nome": nome, "disponivel": True,
                "grupo": "sem_ia" if motor == "busca" else
                         "local" if motor in MOTORES_LOCAIS else "nuvem"}
        if motor in MOTORES_LOCAIS:
            item.update(info_locais[motor])
        elif motor != "busca":
            item["disponivel"] = bool(executavel(motor))
            item["detalhe"] = "CLI encontrado." if item["disponivel"] else "CLI indisponível."
        motores.append(item)
    return motores


def verificar_motor(motor) -> tuple[bool, str | None, str | None]:
    if motor == "busca":
        return True, None, None
    if motor in MOTORES_CLI:
        caminho = executavel(motor)
        return bool(caminho), caminho, None if caminho else "CLI indisponível."
    if motor in MOTORES_LOCAIS:
        from . import local_llm
        item = local_llm.disponibilidade_local(motor, executavel(motor))
        return item["disponivel"], None, None if item["disponivel"] else item["detalhe"]
    return False, None, "Motor desconhecido."


def parser_eventos(motor):
    return {"claude": eventos_claude, "codex": eventos_codex, "agy": eventos_agy}[motor]


def eventos_agy(linhas):
    transmitiu = False
    etapas = set()
    for registro in _registros(linhas):
        evento = registro.get("event")
        if evento == "init" and registro.get("conversation_id"):
            yield "sessao", registro["conversation_id"]
        elif evento == "step_update":
            passo = registro.get("step_update") or {}
            if passo.get("step_type") == "tool":
                comando = (passo.get("tool_info") or {}).get("parameters", {}).get("CommandLine")
                indice = passo.get("step_index")
                chave = indice if indice is not None else comando
                if comando and chave not in etapas:
                    etapas.add(chave)
                    yield "etapa", descrever_comando(comando)
            elif passo.get("step_type") == "agent_response" and passo.get("text_delta"):
                transmitiu = True
                yield "texto", passo["text_delta"]
        elif evento == "result":
            resultado = registro.get("result") or {}
            if resultado.get("status") != "SUCCESS":
                yield "erro", str(resultado.get("error") or resultado.get("message") or FALHA_AGENTE)
                return
            resposta = resultado.get("response") or ""
            if not resposta and not transmitiu and resultado.get("denied_actions"):
                yield "erro", "O Antigravity bloqueou uma permissão necessária para consultar a base."
                return
            if resposta and not transmitiu:
                yield "texto", resposta
            yield "fim", resposta
            return
        elif evento == "error":
            yield "erro", str(registro.get("message") or registro.get("error") or FALHA_AGENTE)
            return


def eventos_local(motor, modelo, db, conversa, memoria_texto, cancelado, *,
                  saidas=None, lock_saidas=None, registrar_cancelamento=None):
    from . import local_llm
    yield from local_llm.executar_local(
        motor, modelo, db, conversa, memoria_texto, cancelado, saidas=saidas,
        lock_saidas=lock_saidas, registrar_cancelamento=registrar_cancelamento)


def descrever_comando(comando):
    achado = _COMANDO_LEIS.search(comando)
    if not achado:
        return ETAPA_CONSULTA
    acao, resto = achado.groups()
    args = [next((campo for campo in grupos if campo), "")
            for grupos in _ARGUMENTOS.findall(resto)]

    def opcao(nome):
        if nome in args:
            indice = args.index(nome) + 1
            if indice < len(args):
                return args[indice]
        return ""

    ref = args[0] if args else ""
    if acao == "dossie":
        return "Gerando dossiê…"
    if acao == "norma":
        artigo = opcao("--artigo")
        nome = ref if not ref.isdecimal() else f"norma {ref}"
        complemento = f", art. {artigo}" if artigo else ""
        return f"Lendo {nome}{complemento}…" if nome else "Lendo norma…"
    municipio = opcao("--municipio")
    if municipio:
        escopo = "em " + (config.MUNICIPIO_FOCO_NOME if municipio == config.MUNICIPIO_FOCO
                          else municipio)
    else:
        escopo = _ESCOPO.get(opcao("--esfera"), "")
    return (f"Buscando “{ref}”" + (f" {escopo}" if escopo else "") + "…"
            if ref else ETAPA_CONSULTA)


def _registros(linhas):
    for linha in linhas:
        try:
            registro = json.loads(linha)
        except json.JSONDecodeError:
            continue
        if isinstance(registro, dict):
            yield registro


def eventos_claude(linhas):
    """Converte a saída do Claude sem repetir blocos completos já transmitidos."""
    transmitiu = False
    houve_deltas = False
    delta_no_bloco = False
    ferramentas = {}
    exibidas = set()

    def etapa(bloco):
        id_ = bloco.get("id")
        comando = bloco.get("input", {}).get("command")
        if comando and (id_ is None or id_ not in exibidas):
            exibidas.add(id_)
            return "etapa", descrever_comando(comando)
        return None

    for registro in _registros(linhas):
        tipo = registro.get("type")
        if tipo == "system" and registro.get("subtype") == "init":
            if sessao := registro.get("session_id"):
                yield "sessao", sessao
        elif tipo == "stream_event":
            evento = registro["event"]
            acao, indice = evento.get("type"), evento.get("index")
            if acao == "content_block_start":
                bloco = evento["content_block"]
                if bloco.get("type") == "tool_use" and bloco.get("name") == "Bash":
                    ferramentas[indice] = (bloco, [])
                    if aviso := etapa(bloco):
                        yield aviso
            elif acao == "content_block_delta":
                delta = evento["delta"]
                if delta["type"] == "text_delta":
                    transmitiu = houve_deltas = delta_no_bloco = True
                    yield "texto", delta["text"]
                if delta["type"] == "input_json_delta" and indice in ferramentas:
                    ferramentas[indice][1].append(delta["partial_json"])
            elif acao == "content_block_stop" and indice in ferramentas:
                bloco, partes = ferramentas.pop(indice)
                if partes:
                    try:
                        entrada = json.loads("".join(partes))
                    except json.JSONDecodeError:
                        continue
                    if isinstance(entrada, dict):
                        if aviso := etapa({**bloco, "input": entrada}):
                            yield aviso
        elif tipo == "assistant":
            for bloco in registro["message"].get("content", []):
                if bloco["type"] == "text" and not delta_no_bloco and bloco.get("text"):
                    transmitiu = True
                    yield "texto", bloco["text"]
                if bloco["type"] == "tool_use" and bloco.get("name") == "Bash":
                    if aviso := etapa(bloco):
                        yield aviso
            delta_no_bloco = False
        elif tipo == "result":
            if registro.get("is_error") or registro.get("subtype", "success") != "success":
                yield "erro", FALHA_AGENTE
                return
            resposta = registro.get("result") or None
            if resposta and not transmitiu:
                yield "texto", resposta
            # A resposta final (última mensagem) substitui textos intermediários do agente.
            yield "fim", resposta
            return


def eventos_codex(linhas):
    comandos = set()
    ultima = None
    for registro in _registros(linhas):
        tipo = registro.get("type")
        if tipo == "thread.started":
            yield "sessao", registro["thread_id"]
        elif tipo in ("item.started", "item.completed"):
            item = registro["item"]
            if item["type"] == "command_execution":
                id_ = item.get("id")
                if id_ is None or id_ not in comandos:
                    comandos.add(id_)
                    yield "etapa", descrever_comando(item["command"])
            if tipo == "item.completed" and item["type"] == "agent_message":
                ultima = item["text"]
                yield "texto", item["text"] + "\n\n"
        elif tipo == "turn.completed":
            yield "fim", ultima
            return
        elif tipo in ("turn.failed", "error"):
            yield "erro", FALHA_AGENTE
            return


def eventos_busca(con, mensagem, cancelado):
    for nome, filtros in GRUPOS_BUSCA:
        if cancelado.is_set():
            return
        yield "etapa", f"Buscando “{mensagem}” · {nome}…"
        resultados = busca.buscar(con, mensagem, limite=LIMITE_GRUPO, **filtros)
        linhas = [f"## {nome}", ""]
        if not resultados:
            linhas.append(SEM_OCORRENCIAS)
        integral = None
        for indice, resultado in enumerate(resultados):
            url = f"norma://{resultado['norma_id']}"
            if artigo := resultado.get("artigo"):
                url += f"?artigo={quote(artigo, safe='')}"
            titulo = resultado["titulo"] or f"Norma {resultado['norma_id']}"
            if rotulo := resultado.get("rotulo"):
                titulo += f" · {rotulo}"
            trecho = (resultado["trecho"] or "").replace("[[", "**").replace("]]", "**")
            fonte = resultado["fonte"] or ""
            link = f" [Fonte]({fonte})" if fonte.lower().startswith(("http://", "https://")) else ""
            linhas.append(f"- [{titulo}]({url}){link}\n\n  {trecho}")
            if indice == 0 and resultado.get("dispositivo_id") is not None:
                integral = (resultado["dispositivo_id"], titulo)
        if integral is not None and not cancelado.is_set():
            dispositivo_id, titulo = integral
            yield "etapa", f"Lendo o texto integral de {titulo}…"
            linha = con.execute("SELECT texto FROM dispositivos WHERE id = ?",
                                (dispositivo_id,)).fetchone()
            if linha is not None:
                texto = (linha["texto"] or "").strip()
                if len(texto) > MAX_ARTIGO_INTEGRAL:
                    texto = texto[:MAX_ARTIGO_INTEGRAL].rstrip() + "… [trecho limitado]"
                if texto:
                    linhas += ["", f"### Texto integral — {titulo}", "", texto]
        yield "texto", "\n".join(linhas) + "\n\n"
    yield "fim", None


@lru_cache(maxsize=8)
def _tem_resume(caminho):
    try:
        ajuda = subprocess.run([caminho, "exec", "resume", "--help"], capture_output=True,
                               timeout=5, creationflags=_SEM_JANELA)
        return ajuda.returncode == 0 and b"exec resume" in ajuda.stdout
    except (OSError, subprocess.TimeoutExpired):
        return False


def _unidades_utf16_cmd(comando, prompt) -> int:
    linha = subprocess.list2cmdline([*comando, f"--print={prompt}"])
    return len(linha.encode("utf-16-le", "surrogatepass")) // 2


def _busca_limite_prompt(comando, limite_sup, montar) -> str:
    lo, hi = 0, limite_sup
    melhor = montar(0)
    while lo < hi:
        meio = (lo + hi + 1) // 2
        candidato = montar(meio)
        if _unidades_utf16_cmd(comando, candidato) <= MAX_CMD_UTF16_AGY:
            lo = meio
            melhor = candidato
        else:
            hi = meio - 1
    return melhor


def _montar_prompt_agy(comando, prefixo, mensagem, base_minima="") -> str:
    mensagem = mensagem[:18000]
    sufixo = f"\n\nUsuário: {mensagem}"
    prefixo_cortado = prefixo[:max(0, 22000 - len(sufixo))]
    prompt = prefixo_cortado + sufixo
    if _unidades_utf16_cmd(comando, prompt) <= MAX_CMD_UTF16_AGY:
        return prompt
    min_prefixo = prefixo_cortado[:len(base_minima)]
    if _unidades_utf16_cmd(comando, min_prefixo + sufixo) <= MAX_CMD_UTF16_AGY:
        extra = prefixo_cortado[len(min_prefixo):]
        return _busca_limite_prompt(
            comando, len(extra), lambda k: min_prefixo + extra[:k] + sufixo)
    cabecalho = min_prefixo + "\n\nUsuário: "
    if _unidades_utf16_cmd(comando, cabecalho) <= MAX_CMD_UTF16_AGY:
        return _busca_limite_prompt(
            comando, len(mensagem), lambda k: cabecalho + mensagem[:k])
    return _busca_limite_prompt(comando, len(prompt), lambda k: prompt[:k])


def comando_agente(motor, caminho, conversa, memoria="", modelo=None) -> tuple[list[str], str | None]:
    """memoria: bloco de memoria.para_prompt(), anexado ao prompt de sistema."""
    sistema = PROMPT_LIA + memoria
    sessao = conversa.get("sessoes", {}).get(motor)
    mensagem = conversa["mensagens"][-1]["texto"]
    if motor == "agy":
        permissoes = {
            "allow": ["command(*)"],
            "deny": [f"command(python -m leis {acao})" for acao in
                     ("importar", "indexar", "coletar-doem")] +
                    [f"command({acao})" for acao in
                     ("rm", "del", "rmdir", "Remove-Item", "format",
                      "git push", "git commit", "git reset", "git checkout", "git clean")],
        }
        comando = [caminho, "--output-format", "stream-json", "--mode", "accept-edits",
                   "--disable-slash-commands", "--add-dir", str(config.PROJETO),
                   "--settings", json.dumps({"permissions": permissoes}, ensure_ascii=False)]
        if modelo:
            comando.extend(["--model", modelo])
        if sessao:
            comando.extend(["--conversation", sessao])
            prefixo = memoria
            base_minima = ""
        else:
            historico = "\n".join(f"{m['papel']}: {m['texto']}" for m in
                                 conversa["mensagens"][-LIMITE_HISTORICO:-1])
            prefixo = f"{sistema}\n\nHistórico:\n{historico[-MAX_CARACTERES_HISTORICO:]}"
            base_minima = PROMPT_LIA
        # Preserva o sistema e a mensagem mais recente sem estourar CreateProcessW (UTF-16).
        prompt = _montar_prompt_agy(comando, prefixo, mensagem, base_minima=base_minima)
        return [*comando, f"--print={prompt}"], None
    if motor == "claude":
        comando = [
            caminho, "-p", "--output-format", "stream-json", "--verbose",
            "--include-partial-messages", "--append-system-prompt", sistema,
            "--tools", "Bash,Read,Glob,Grep", "--permission-mode", "dontAsk",
            "--allowedTools", "Bash(python -m leis buscar:*)", "Bash(python -m leis norma:*)",
            "Bash(python -m leis dossie:*)", "Read", "Glob", "Grep",
        ]
        if sessao:
            comando.extend(["--resume", sessao])
        return comando, mensagem

    # --add-dir concede escrita e não é usado. Se o sandbox da instalação
    # impedir a leitura da pasta externa do índice, use o motor Busca direta.
    comando = [caminho, "exec", "-s", "read-only", "-c", 'approval_policy="never"']
    if sessao and _tem_resume(caminho):
        # Na retomada o Codex não recebe prompt de sistema novo: a memória vai junto da mensagem.
        texto = f"{memoria.strip()}\n\nUsuário: {mensagem}" if memoria else mensagem
        return [*comando, "resume", "--json", "--skip-git-repo-check", sessao, "-"], texto
    historico = "\n".join(f"{m['papel']}: {m['texto']}" for m in
                          conversa["mensagens"][-LIMITE_HISTORICO:-1])
    prompt = f"{sistema}\n\nHistórico:\n{historico[-MAX_CARACTERES_HISTORICO:]}\n\nUsuário: {mensagem}"
    return [*comando, "--json", "--skip-git-repo-check", "-"], prompt


def iniciar_agente(comando, db):
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "LEIS_DB": str(db.resolve())}
    env.pop("CLAUDECODE", None)
    return subprocess.Popen(
        comando, cwd=config.PROJETO, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, encoding="utf-8", errors="replace", creationflags=_SEM_JANELA,
        start_new_session=os.name != "nt",
    )


def matar_agente(processo):
    if processo.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(processo.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=5, creationflags=_SEM_JANELA)
        except (OSError, subprocess.TimeoutExpired):
            # O processo principal ainda pode ser encerrado se taskkill falhar.
            pass
        if processo.poll() is None:
            processo.kill()
    else:
        try:
            os.killpg(processo.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
