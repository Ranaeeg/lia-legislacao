"""Servidor HTTP local da LIA."""
import argparse
from contextlib import closing
from datetime import date
from errno import EADDRINUSE
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import mimetypes
import os
from pathlib import Path
import select
import shutil
import socket
import subprocess
import sys
from threading import Event, RLock, Thread
import time
from urllib.parse import parse_qs, quote, unquote, urlsplit
from urllib.request import Request, urlopen
import webbrowser

from leis import busca, config
from leis.processos import SEM_JANELA
from . import memoria, motores
from .conversas import Conversas, exportar_md


LOGGER = logging.getLogger(__name__)
mimetypes.add_type("font/woff2", ".woff2")
VERSAO = "1.1.0"
STATIC = Path(__file__).resolve().parent / "static"
PORTA_PADRAO = 8765
TENTATIVAS_PORTA = 10
HOST_PADRAO = "127.0.0.1"
HOSTS_LOCAIS = {"127.0.0.1", "localhost", "::1"}
MAX_CORPO = 128 * 1024
# Encerramento por ociosidade (só no servidor iniciado pelo atalho/modo padrão).
# 3 min por padrão: o Edge minimizado atrasa timers para ~1/min, e a presença vem a cada 30 s.
VAR_OCIOSO = "LIA_OCIOSO_MIN"
OCIOSO_MIN_PADRAO = 3.0
INTERVALO_VIGIA_MAX = 5.0
FORMATOS = {"md": ("md",), "docx": ("docx",), "ambos": ("md", "docx")}
ESFERAS = ("federal", "estadual", "municipal")
CAMPOS_NORMA = ("id", "titulo", "esfera", "municipio", "tipo", "numero", "ano",
                "data", "ementa", "fonte", "revogada", "situacao")
CAMPOS_DISPOSITIVO = ("ordem", "rotulo", "artigo", "titulo_secao", "texto")
CAMPOS_CONVERSA = ("id", "titulo", "motor", "criada_em", "atualizada_em", "mensagens")
_MOTORES_CLI_PADRAO = ("claude", "codex", "agy")
_MOTORES_LOCAIS_PADRAO = ("ollama", "openai_local")
_MOTORES_ARQUIVOS_PADRAO = ("claude", "agy", "ollama", "openai_local")
PRAZO_ENCERRAR_AGENTE = 5
ERRO_INTERNO = "Não foi possível concluir a operação."
NAO_ENCONTRADO = "Recurso não encontrado."
CHAT_ATIVO = "Já existe uma resposta em andamento nesta conversa."
CHAT_CANCELADO = "Resposta cancelada."
MOTOR_INDISPONIVEL = "O CLI do motor selecionado está indisponível."
ORIGEM_INVALIDA = "Origem da requisição inválida."
JSON_INVALIDO = "Envie um objeto JSON válido em UTF-8."
CORPO_GRANDE = "O corpo da requisição excede o tamanho permitido."
CAMPO_INVALIDO = "Campo inválido: {}."
REFERENCIA_INVALIDA = "Informe id ou ref para localizar a norma."
NORMA_AUSENTE = "Norma não encontrada."
ARTIGO_AUSENTE = "Artigo não encontrado."
ERROS_CONEXAO = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)


class ErroAPI(Exception):
    def __init__(self, status, mensagem):
        super().__init__(mensagem)
        self.status = status


def _campo(dados, nome, tipo=str, *, padrao=None, aceitar=lambda valor: True):
    if nome not in dados and padrao is not None:
        return padrao
    valor = dados.get(nome)
    if type(valor) is str:
        valor = valor.strip()
        if not valor or any(0xD800 <= ord(letra) <= 0xDFFF for letra in valor):
            raise ErroAPI(400, CAMPO_INVALIDO.format(nome))
    if type(valor) is not tipo or not aceitar(valor):
        raise ErroAPI(400, CAMPO_INVALIDO.format(nome))
    return valor


def _nome_simples(nome):
    return (bool(nome) and nome != "." and ".." not in nome
            and not any(letra in nome for letra in "/\\:")
            and all(ord(letra) >= 32 for letra in nome))


def _arquivo(pasta, nome, *, subpastas=False):
    partes = nome.split("/") if subpastas else [nome]
    if not partes or not all(_nome_simples(parte) for parte in partes):
        raise ErroAPI(404, NAO_ENCONTRADO)
    raiz = pasta.resolve()
    caminho = raiz.joinpath(*partes).resolve()
    if (raiz not in caminho.parents if subpastas else caminho.parent != raiz) or not caminho.is_file():
        raise ErroAPI(404, NAO_ENCONTRADO)
    return caminho


def _links(nomes):
    return [{"nome": nome, "url": f"/api/arquivo/{quote(nome, safe='')}"} for nome in nomes]


def _projecao(linha, campos):
    return {campo: linha[campo] for campo in campos}


def _projecao_conversa(conversa):
    dados = _projecao(conversa, CAMPOS_CONVERSA)
    if conversa.get("modelo"):
        dados["modelo"] = conversa["modelo"]
    return dados


def _pode_gerar_arquivos(motor):
    verificador = getattr(motores, "pode_gerar_arquivos", None)
    if verificador is not None:
        return verificador(motor)
    return motor in _MOTORES_ARQUIVOS_PADRAO


def _base(con):
    totais = {linha["esfera"]: linha["total"] for linha in con.execute(
        "SELECT esfera, count(*) AS total FROM normas GROUP BY esfera"
    )}
    foco = con.execute("SELECT count(*) FROM normas WHERE esfera = ? AND municipio_slug = ?",
                       ("municipal", config.MUNICIPIO_FOCO)).fetchone()[0]
    meta = dict(con.execute("SELECT chave, valor FROM meta").fetchall())
    return {
        "total": sum(totais.values()), **{esfera: totais.get(esfera, 0) for esfera in ESFERAS},
        "barra_do_choca": foco,
        "atualizado_em": meta.get("indexado_em") or meta.get("ultima_indexacao") or "",
    }


def _norma(con, filtros):
    id_ = filtros.get("id", "").strip()
    ref = filtros.get("ref", "").strip()
    if (not id_ and not ref) or (id_ and (not id_.isascii() or not id_.isdecimal())):
        raise ErroAPI(400, REFERENCIA_INVALIDA)
    norma = busca.obter_norma(con, id_ or ref)
    if norma is None:
        raise ErroAPI(404, NORMA_AUSENTE)
    if "artigo" in filtros:
        dispositivo = busca.artigo(con, norma["id"], filtros["artigo"])
        if dispositivo is None:
            raise ErroAPI(404, ARTIGO_AUSENTE)
        dispositivos = [dispositivo]
    else:
        dispositivos = con.execute(
            "SELECT ordem, rotulo, artigo, titulo_secao, texto FROM dispositivos "
            "WHERE norma_id = ? ORDER BY ordem", (norma["id"],),
        )
    return {"norma": _projecao(norma, CAMPOS_NORMA),
            "dispositivos": [_projecao(d, CAMPOS_DISPOSITIVO) for d in dispositivos]}


def _opcoes_busca(dados):
    opcoes = {
        "vigentes": _campo(dados, "vigentes", bool, padrao=False),
        "nivel": _campo(dados, "nivel", padrao="dispositivo",
                        aceitar=lambda v: v in ("dispositivo", "norma")),
        "limite": _campo(dados, "limite", int, padrao=20, aceitar=lambda v: 0 <= v),
    }
    if "esfera" in dados:
        opcoes["esfera"] = _campo(dados, "esfera", aceitar=lambda v: v in ESFERAS)
    if "municipio" in dados:
        opcoes["municipio"] = _campo(dados, "municipio")
    return opcoes


class Execucao:
    def __init__(self):
        self.cancelado = Event()
        self.lock = RLock()
        self.processo = None
        self.canceladores = []

    def registrar_cancelamento(self, fn):
        if fn is None:
            return
        with self.lock:
            if not self.cancelado.is_set():
                self.canceladores.append(fn)
                return
        try:
            fn()
        except Exception:
            pass

    def iniciar(self, comando, db):
        with self.lock:
            if self.cancelado.is_set():
                return None
            self.processo = motores.iniciar_agente(comando, db)
            return self.processo

    def cancelar(self):
        with self.lock:
            self.cancelado.set()
            self.encerrar()

    def encerrar(self):
        with self.lock:
            canceladores = list(self.canceladores)
            self.canceladores.clear()
            for fn in canceladores:
                try:
                    fn()
                except Exception:
                    pass
            if self.processo is not None:
                motores.matar_agente(self.processo)


class Servidor(ThreadingHTTPServer):
    allow_reuse_port = False

    def __init__(self, endereco, *, db=None, conversas=None, static=STATIC, saidas=None,
                 memoria=None, ocioso=None, relogio=time.monotonic):
        # ocioso: segundos sem presença/requisição até desligar sozinho; None desativa.
        self.ocioso = ocioso
        self.relogio = relogio
        self.lock_atividade = RLock()
        self.ultima_atividade = relogio()
        self.requisicoes_ativas = 0
        self.parado = Event()
        self.db = Path(db if db is not None else config.DB)
        self.conversas = Conversas(conversas)
        self.static = Path(static)
        self.saidas = Path(saidas if saidas is not None else config.SAIDAS)
        self.lock_saidas = RLock()
        self.memoria = Path(memoria) if memoria is not None else memoria_padrao()
        self.chats = {}
        super().__init__(endereco, Requisicao)

    def server_bind(self):
        if os.name == "nt":
            self.allow_reuse_address = False
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def arquivos(self):
        return {p.name for p in self.saidas.glob("*")
                if _nome_simples(p.name) and p.is_file() and not p.is_symlink()}

    def registrar_atividade(self, delta=0):
        with self.lock_atividade:
            self.requisicoes_ativas += delta
            self.ultima_atividade = self.relogio()

    def ocioso_ha(self):
        """Segundos sem atividade; 0 enquanto há requisição ou chat/motor em andamento."""
        with self.lock_atividade, self.conversas.lock:
            if self.requisicoes_ativas or self.chats:
                return 0.0
            return self.relogio() - self.ultima_atividade

    def vigiar_ociosidade(self, intervalo=None):
        """Desliga (mesmo caminho de /api/desligar) após `ocioso` s sem uso. Rode numa thread."""
        if self.ocioso is None:
            return
        intervalo = intervalo or min(max(self.ocioso / 6, 0.05), INTERVALO_VIGIA_MAX)
        while not self.parado.wait(intervalo):
            if self.ocioso_ha() >= self.ocioso:
                LOGGER.info("LIA ociosa há %.0f s: desligando.", self.ocioso)
                self.shutdown()
                return

    def server_close(self):
        self.parado.set()
        with self.conversas.lock:
            chats = list(self.chats.values())
        try:
            for chat in chats:
                chat.cancelar()
        finally:
            super().server_close()


class Requisicao(BaseHTTPRequestHandler):
    def log_message(self, formato, *args):
        LOGGER.debug(formato, *args)

    def _responder(self, status, dados):
        corpo = json.dumps(dados, ensure_ascii=False).encode("utf-8")
        self._cabecalhos(status, "application/json; charset=utf-8", len(corpo))
        self.wfile.write(corpo)

    def _cabecalhos(self, status, tipo, tamanho=None, **extras):
        self.send_response(status)
        self.send_header("Content-Type", tipo)
        self.send_header("X-Content-Type-Options", "nosniff")
        if "Cache_Control" not in extras:
            extras["Cache_Control"] = "no-cache"
        if tamanho is not None:
            self.send_header("Content-Length", str(tamanho))
        for nome, valor in extras.items():
            self.send_header(nome.replace("_", "-"), valor)
        self.end_headers()

    def _baixar(self, pasta, nome, anexo=False, *, subpastas=False):
        caminho = _arquivo(pasta, unquote(nome), subpastas=subpastas)
        tipo = mimetypes.guess_type(caminho.name)[0] or "application/octet-stream"
        if tipo.startswith("text/") or tipo == "application/javascript":
            tipo += "; charset=utf-8"
        extras = {}
        if anexo:
            extras["Content_Disposition"] = f"attachment; filename*=UTF-8''{quote(caminho.name)}"
        with caminho.open("rb") as arquivo:
            self._cabecalhos(200, tipo, os.fstat(arquivo.fileno()).st_size, **extras)
            shutil.copyfileobj(arquivo, self.wfile)

    def _corpo(self):
        try:
            tamanho = int(self.headers.get("Content-Length", "0"))
        except ValueError as erro:
            raise ErroAPI(400, JSON_INVALIDO) from erro
        if tamanho > MAX_CORPO:
            raise ErroAPI(413, CORPO_GRANDE)
        if tamanho <= 0 or self.headers.get("Transfer-Encoding"):
            raise ErroAPI(400, JSON_INVALIDO)
        try:
            dados = json.loads(self.rfile.read(tamanho).decode("utf-8"))
        except (ValueError, RecursionError) as erro:
            raise ErroAPI(400, JSON_INVALIDO) from erro
        if not isinstance(dados, dict):
            raise ErroAPI(400, JSON_INVALIDO)
        return dados

    def _verificar_origem(self):
        host = self.headers.get("Host", "")
        origem = self.headers.get("Origin")
        ligado = self.server.server_address[0]
        try:
            nome = urlsplit(f"//{host}").hostname
        except ValueError as erro:
            raise ErroAPI(403, ORIGEM_INVALIDA) from erro
        if ligado in HOSTS_LOCAIS and nome not in HOSTS_LOCAIS:
            raise ErroAPI(403, ORIGEM_INVALIDA)
        if (origem is not None and origem != f"http://{host}") or (
            self.headers.get("Sec-Fetch-Site") == "cross-site"
        ):
            raise ErroAPI(403, ORIGEM_INVALIDA)

    def _tratar(self):
        self.server.registrar_atividade(1)
        try:
            self._verificar_origem()
            self._rota()
        except ERROS_CONEXAO:
            return
        except ErroAPI as erro:
            self._responder(erro.status, {"erro": str(erro)})
        except FileNotFoundError:
            self._responder(404, {"erro": NAO_ENCONTRADO})
        except Exception:
            LOGGER.exception("Falha em requisição da LIA")
            self._responder(500, {"erro": ERRO_INTERNO})
        finally:
            self.server.registrar_atividade(-1)

    do_GET = do_POST = do_PATCH = do_DELETE = _tratar

    def _rota(self):
        url = urlsplit(self.path)
        caminho = url.path
        srv = self.server
        if self.command == "GET":
            if caminho == "/" or caminho.startswith("/static/"):
                return self._baixar(srv.static, caminho.removeprefix("/static/") if caminho != "/"
                                    else "index.html", subpastas=True)
            if caminho.startswith("/api/arquivo/"):
                return self._baixar(srv.saidas, caminho.removeprefix("/api/arquivo/"), anexo=True)
            if caminho == "/api/status":
                with closing(busca.conectar(srv.db)) as con:
                    dados = _base(con)
                return self._responder(200, {"nome": "LIA", "versao": VERSAO, "base": dados,
                                             "motores": motores.disponibilidade()})
            if caminho == "/api/norma":
                filtros = {nome: valores[0] for nome, valores in
                           parse_qs(url.query, keep_blank_values=True).items()}
                with closing(busca.conectar(srv.db)) as con:
                    return self._responder(200, _norma(con, filtros))
            if caminho == "/api/conversas":
                return self._responder(200, srv.conversas.listar())
        if caminho.startswith("/api/conversas/"):
            return self._conversa(caminho.removeprefix("/api/conversas/"))
        if self.command == "POST":
            if caminho == "/api/buscar":
                dados = self._corpo()
                consulta = _campo(dados, "consulta")
                opcoes = _opcoes_busca(dados)
                with closing(busca.conectar(srv.db)) as con:
                    resultados = busca.buscar(con, consulta, **opcoes)
                return self._responder(200, {"resultados": resultados})
            if caminho == "/api/dossie":
                return self._dossie(self._corpo())
            if caminho == "/api/ficha":
                return self._ficha(self._corpo())
            if caminho == "/api/chat":
                return self._chat(self._corpo())
            if caminho == "/api/presenca":
                # Batida da janela (30 s + sendBeacon no pagehide); a atividade já foi registrada.
                return self._responder(200, {"ok": True})
            if caminho == "/api/desligar":
                if self.client_address[0] not in HOSTS_LOCAIS:
                    raise ErroAPI(403, ORIGEM_INVALIDA)
                self._responder(200, {"ok": True})
                Thread(target=srv.shutdown, daemon=True).start()
                return None
            if caminho == "/api/chat/cancelar":
                id_ = _campo(self._corpo(), "conversa_id")
                with srv.conversas.lock:
                    chat = srv.chats.get(id_)
                if chat is not None:
                    chat.cancelar()
                return self._responder(200, {"ok": True})
        raise ErroAPI(404, NAO_ENCONTRADO)

    def _conversa(self, id_):
        srv = self.server
        if id_.endswith("/exportar"):
            if self.command != "GET":
                raise ErroAPI(404, NAO_ENCONTRADO)
            return self._exportar_conversa(id_.removesuffix("/exportar"))
        if self.command == "GET":
            return self._responder(200, _projecao_conversa(srv.conversas.obter(id_)))
        if self.command == "PATCH":
            titulo = _campo(self._corpo(), "titulo")
            return self._responder(200, _projecao_conversa(srv.conversas.renomear(id_, titulo)))
        if self.command == "DELETE":
            with srv.conversas.lock:
                if id_ in srv.chats:
                    raise ErroAPI(409, CHAT_ATIVO)
                srv.conversas.excluir(id_)
            return self._responder(200, {"ok": True})
        raise ErroAPI(404, NAO_ENCONTRADO)

    def _dossie(self, dados):
        tema = _campo(dados, "tema")
        formato = _campo(dados, "formato", aceitar=lambda v: v in FORMATOS)
        consultas = None
        if "consultas" in dados:
            valores = _campo(dados, "consultas", list)
            consultas = [_campo({"consultas": v}, "consultas") for v in valores]
        # Aproveita os exportadores existentes, inclusive a escolha de nomes sem sobrescrita.
        from leis import relatorios
        srv = self.server
        with closing(busca.conectar(srv.db)) as con:
            dossie = relatorios.dossie(con, tema, consultas)
        base = f"{date.today().isoformat()}_{relatorios._slug(dossie['tema']) or 'relatorio'}"
        exportadores = {"md": relatorios.exportar_md, "docx": relatorios.exportar_docx}
        with srv.lock_saidas:
            nomes = [
                exportadores[ext](dossie, srv.saidas / f"{base}.{ext}").name
                for ext in FORMATOS[formato]
            ]
        self._responder(200, {"arquivos": _links(nomes)})

    def _ficha(self, dados):
        ref = _campo(dados, "ref")
        formato = _campo(dados, "formato", aceitar=lambda v: v in FORMATOS)
        from leis import relatorios
        srv = self.server
        with closing(busca.conectar(srv.db)) as con:
            norma = busca.obter_norma(con, ref)
            if norma is None:
                raise ErroAPI(404, NORMA_AUSENTE)
            ficha = relatorios.ficha_norma(con, norma["id"])
        base = f"{date.today().isoformat()}_ficha-{relatorios._slug(ficha['titulo']) or 'norma'}"
        exportadores = {"md": relatorios.exportar_md, "docx": relatorios.exportar_docx}
        with srv.lock_saidas:
            nomes = [
                exportadores[ext](ficha, srv.saidas / f"{base}.{ext}").name
                for ext in FORMATOS[formato]
            ]
        self._responder(200, {"arquivos": _links(nomes)})

    def _exportar_conversa(self, id_):
        srv = self.server
        conversa = srv.conversas.obter(id_)
        from leis import relatorios
        nome = relatorios._slug(conversa["titulo"]) or "conversa"
        corpo = exportar_md(conversa).encode("utf-8")
        self._cabecalhos(200, "text/markdown; charset=utf-8", len(corpo),
                         Content_Disposition=f"attachment; filename*=UTF-8''{quote(nome + '.md')}")
        self.wfile.write(corpo)
        return None

    def _sse(self, evento, dados):
        json_ = json.dumps(dados, ensure_ascii=False)
        self.wfile.write(f"event: {evento}\ndata: {json_}\n\n".encode("utf-8"))
        self.wfile.flush()

    def _vigiar_cliente(self, chat, encerrado):
        # O CLI pode ficar sem emitir eventos enquanto uma ferramenta trabalha.
        # Nesse intervalo, o socket ainda sinaliza que o cliente o fechou.
        while not encerrado.is_set():
            try:
                legiveis, _, _ = select.select([self.connection], [], [], 0.2)
                if not legiveis:
                    continue
                if self.connection.recv(1, socket.MSG_PEEK):
                    return
            except (OSError, ValueError):
                pass
            if not encerrado.is_set():
                chat.cancelar()
            return

    def _eventos_chat(self, chat, motor, caminho, conversa):
        srv = self.server
        if motor == "busca":
            with closing(busca.conectar(srv.db)) as con:
                yield from motores.eventos_busca(con, conversa["mensagens"][-1]["texto"], chat.cancelado)
            return
        mem = memoria.para_prompt(srv.memoria)
        modelo = conversa.get("modelo")
        if motor in getattr(motores, "MOTORES_LOCAIS", _MOTORES_LOCAIS_PADRAO):
            try:
                yield from motores.eventos_local(
                    motor, modelo, srv.db, conversa, mem, chat.cancelado,
                    saidas=srv.saidas, lock_saidas=srv.lock_saidas,
                    registrar_cancelamento=chat.registrar_cancelamento,
                )
            finally:
                with chat.lock:
                    chat.encerrar()
            return
        if modelo is not None:
            comando, prompt = motores.comando_agente(motor, caminho, conversa, mem, modelo=modelo)
        else:
            comando, prompt = motores.comando_agente(motor, caminho, conversa, mem)
        processo = chat.iniciar(comando, srv.db)
        if processo is None:
            return
        try:
            try:
                if processo.stdin is not None:
                    with processo.stdin as entrada:
                        if prompt is not None:
                            entrada.write(prompt + "\n")
            except BrokenPipeError as erro:
                if chat.cancelado.is_set():
                    return
                raise RuntimeError(motores.FALHA_AGENTE) from erro
            selecionar_parser = getattr(motores, "parser_eventos", None)
            if selecionar_parser is not None:
                parser = selecionar_parser(motor)
            else:
                parser = motores.eventos_claude if motor == "claude" else motores.eventos_codex
            for evento, valor in parser(processo.stdout):
                if evento == "fim":
                    # Aguarda o CLI persistir a sessão antes de permitir a próxima mensagem.
                    try:
                        processo.wait(timeout=PRAZO_ENCERRAR_AGENTE)
                    except subprocess.TimeoutExpired:
                        yield "erro", motores.FALHA_AGENTE
                        return
                    if processo.returncode != 0:
                        yield "erro", motores.FALHA_AGENTE
                        return
                yield evento, valor
        finally:
            with chat.lock:
                try:
                    chat.encerrar()
                finally:
                    processo.stdout.close()
                    processo.wait()
                    chat.processo = None

    def _chat(self, dados):
        mensagem = _campo(dados, "mensagem")
        motor = _campo(dados, "motor", aceitar=lambda v: v in motores.NOMES)
        modelo = _campo(dados, "modelo") if dados.get("modelo") is not None else None
        id_ = _campo(dados, "conversa_id") if dados.get("conversa_id") is not None else None
        motores_cli = getattr(motores, "MOTORES_CLI", _MOTORES_CLI_PADRAO)
        motores_locais = getattr(motores, "MOTORES_LOCAIS", _MOTORES_LOCAIS_PADRAO)
        caminho = None
        erro_motor = None
        if motor in motores_locais:
            verificar = getattr(motores, "verificar_motor", None)
            if verificar is None:
                erro_motor = MOTOR_INDISPONIVEL
            else:
                resultado = verificar(motor)
                if not resultado[0]:
                    detalhe = resultado[2] if len(resultado) > 2 else None
                    alternativo = resultado[1] if len(resultado) > 1 else None
                    erro_motor = detalhe or alternativo or MOTOR_INDISPONIVEL
        elif motor in motores_cli or motor != "busca":
            caminho = motores.executavel(motor)
            if not caminho:
                erro_motor = MOTOR_INDISPONIVEL
        srv = self.server
        chat = Execucao()
        with srv.conversas.lock:
            if id_ in srv.chats:
                raise ErroAPI(409, CHAT_ATIVO)
            if modelo is not None:
                conversa = srv.conversas.iniciar(id_, mensagem, motor, modelo=modelo)
            else:
                conversa = srv.conversas.iniciar(id_, mensagem, motor)
            id_ = conversa["id"]
            srv.chats[id_] = chat

        encerrado = Event()
        vigia = Thread(target=self._vigiar_cliente, args=(chat, encerrado), daemon=True)
        try:
            self._cabecalhos(200, "text/event-stream", Cache_Control="no-cache")
            self._sse("inicio", {"conversa_id": id_, "titulo": conversa["titulo"]})
            if erro_motor is not None:
                self._sse("erro", {"mensagem": erro_motor})
                return
            vigia.start()
            self._transmitir(chat, motor, caminho, conversa)
        except ERROS_CONEXAO:
            chat.cancelar()
        finally:
            encerrado.set()
            if vigia.ident is not None:
                vigia.join()
            with srv.conversas.lock:
                srv.chats.pop(id_, None)

    def _transmitir(self, chat, motor, caminho, conversa):
        # Motores que geram arquivos e a rota de dossiês escrevem na mesma pasta.
        # O intervalo entre as duas listagens precisa pertencer a uma só resposta.
        if not _pode_gerar_arquivos(motor):
            return self._emitir_eventos(chat, motor, caminho, conversa)
        while not chat.cancelado.is_set():
            if self.server.lock_saidas.acquire(timeout=0.2):
                try:
                    return self._emitir_eventos(chat, motor, caminho, conversa)
                finally:
                    self.server.lock_saidas.release()
        self._sse("erro", {"mensagem": CHAT_CANCELADO})

    def _aprender(self, motor, conversa, notas):
        # Falha ao gravar no vault (OneDrive, arquivo aberto) nunca derruba a resposta.
        try:
            memoria.registrar(self.server.memoria, notas)
            if len(conversa["mensagens"]) == 1:
                modelo = conversa.get("modelo")
                identificador = f"{motor}:{modelo}" if modelo else motor
                memoria.registrar_uso(self.server.memoria, identificador, conversa["titulo"])
        except OSError:
            LOGGER.exception("Falha ao gravar a memória da LIA")

    def _emitir_eventos(self, chat, motor, caminho, conversa):
        srv = self.server
        pode_arquivos = _pode_gerar_arquivos(motor)
        deltas, etapas = [], []
        sessao = None
        erro = motores.FALHA_AGENTE
        try:
            antes = srv.arquivos() if pode_arquivos else set()
            with closing(self._eventos_chat(chat, motor, caminho, conversa)) as eventos:
                for evento, valor in eventos:
                    if chat.cancelado.is_set():
                        break
                    if evento == "sessao":
                        sessao = valor
                    if evento == "etapa":
                        etapas.append(valor)
                        self._sse(evento, {"texto": valor})
                    if evento == "texto":
                        deltas.append(valor)
                        self._sse(evento, {"delta": valor})
                    if evento == "erro":
                        erro = valor
                        break
                    if evento == "fim":
                        texto, notas = memoria.extrair(valor or "".join(deltas))
                        arquivos = _links(sorted(srv.arquivos() - antes)) if pode_arquivos else []
                        with chat.lock:
                            if chat.cancelado.is_set():
                                break
                            srv.conversas.finalizar(conversa["id"], motor, sessao, texto, etapas)
                        self._aprender(motor, conversa, notas)
                        self._sse("fim", {"texto": texto, "arquivos": arquivos})
                        return
        except ERROS_CONEXAO:
            raise
        except Exception:
            LOGGER.exception("Falha durante a resposta da LIA")
            erro = ERRO_INTERNO
        self._sse("erro", {"mensagem": CHAT_CANCELADO if chat.cancelado.is_set() else erro})


def memoria_padrao():
    return memoria.caminho_padrao()


def _abrir_navegador(url):
    pastas = [Path(os.environ[variavel]) for variavel in (
        "PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA",
    ) if variavel in os.environ]
    for fornecedor, produto, exe in (("Microsoft", "Edge", "msedge.exe"),
                                      ("Google", "Chrome", "chrome.exe")):
        candidatos = [p / fornecedor / produto / "Application" / exe for p in pastas]
        navegador = shutil.which(exe) or next((str(p) for p in candidatos if p.is_file()), None)
        if navegador:
            try:
                subprocess.Popen([navegador, f"--app={url}"], creationflags=SEM_JANELA)
                return
            except OSError:
                LOGGER.debug("Falha ao abrir %s", navegador, exc_info=True)
    webbrowser.open(url)


def _criar_atalho():
    if os.name != "nt":
        print("A criação de atalho está disponível no Windows.", file=sys.stderr)
        return 1
    env = {**os.environ, "LIA_PROJETO": str(config.PROJETO), "LIA_STATIC": str(STATIC),
           "LIA_PY": _pythonw()}
    script = (
        "$sh = New-Object -ComObject WScript.Shell\n"
        "$p = Join-Path ($sh.SpecialFolders.Item('Desktop')) 'LIA.lnk'\n"
        "$link = $sh.CreateShortcut($p)\n"
        "$link.TargetPath = $env:LIA_PY\n"
        "$link.Arguments = '-m leis app'\n"
        "$link.WorkingDirectory = $env:LIA_PROJETO\n"
        "$link.Description = 'LIA - assistente de legislacao'\n"
        "$icone = Join-Path $env:LIA_STATIC 'lia.ico'\n"
        "if (Test-Path -LiteralPath $icone) { $link.IconLocation = $icone }\n"
        "$link.Save()"
    )
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                    "$ErrorActionPreference = 'Stop'\n" + script],
                   env=env, check=True, creationflags=SEM_JANELA)
    print("Atalho LIA criado na Área de Trabalho.")
    return 0


# --- Execução em segundo plano -------------------------------------------------------------

def _estado_arquivo():
    return Path(config.DADOS) / "lia" / "servidor.json"


def _url_ativa(porta_preferida=PORTA_PADRAO):
    """URL de uma LIA já em execução (porta registrada ou padrão), ou None."""
    portas = []
    try:
        portas.append(int(json.loads(_estado_arquivo().read_text(encoding="utf-8"))["porta"]))
    except (OSError, ValueError, KeyError, TypeError):
        pass
    portas.append(porta_preferida)
    for porta in dict.fromkeys(portas):
        url = f"http://{HOST_PADRAO}:{porta}"
        try:
            with urlopen(f"{url}/api/status", timeout=3.0) as resposta:
                if json.loads(resposta.read().decode("utf-8")).get("nome") == "LIA":
                    return url
        except (OSError, ValueError):
            continue
    return None


def _pythonw():
    candidato = Path(sys.executable).with_name("pythonw.exe")
    return str(candidato) if candidato.is_file() else sys.executable


def _ocioso_min_padrao():
    """Minutos de ociosidade do modo padrão (LIA_OCIOSO_MIN; 0 desativa)."""
    valor = os.environ.get(VAR_OCIOSO, "").strip()
    if not valor:
        return OCIOSO_MIN_PADRAO
    try:
        minutos = float(valor)
    except ValueError as erro:
        raise ValueError(f"{VAR_OCIOSO} deve ser um número de minutos (0 desativa).") from erro
    if minutos < 0:
        raise ValueError(f"{VAR_OCIOSO} deve ser um número de minutos (0 desativa).")
    return minutos


def _iniciar_em_segundo_plano(porta, ocioso_min=None):
    """Inicia o servidor sem janela, desacoplado deste processo, e espera ficar pronto.

    Com `ocioso_min`, o servidor desliga sozinho após esse tempo sem a janela aberta.
    """
    comando = [_pythonw(), "-m", "leis", "app", "--servir", "--porta", str(porta)]
    if ocioso_min:
        comando += ["--ocioso-min", str(ocioso_min)]
    flags = SEM_JANELA | getattr(subprocess, "DETACHED_PROCESS", 0) \
        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen(comando, cwd=str(config.PROJETO), creationflags=flags, close_fds=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL)
    for _ in range(60):
        url = _url_ativa(porta)
        if url:
            return url
        time.sleep(0.25)
    return None


def _parar():
    url = _url_ativa()
    if not url:
        print("A LIA não está em execução.")
        return 0
    pedido = Request(f"{url}/api/desligar", data=b"{}", method="POST",
                     headers={"Content-Type": "application/json"})
    try:
        urlopen(pedido, timeout=5).close()
    except OSError:
        pass
    print("LIA desligada.")
    return 0


def _inicializacao_windows(ativar):
    if os.name != "nt":
        print("Disponível apenas no Windows.", file=sys.stderr)
        return 1
    pasta = Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    atalho = pasta / "LIA (servidor).lnk"
    if not ativar:
        atalho.unlink(missing_ok=True)
        print("A LIA não iniciará mais com o Windows.")
        return 0
    env = {**os.environ, "LIA_LNK": str(atalho), "LIA_PY": _pythonw(),
           "LIA_PROJETO": str(config.PROJETO), "LIA_STATIC": str(STATIC)}
    script = (
        "$sh = New-Object -ComObject WScript.Shell\n"
        "$link = $sh.CreateShortcut($env:LIA_LNK)\n"
        "$link.TargetPath = $env:LIA_PY\n"
        "$link.Arguments = '-m leis app --sem-janela'\n"
        "$link.WorkingDirectory = $env:LIA_PROJETO\n"
        "$icone = Join-Path $env:LIA_STATIC 'lia.ico'\n"
        "if (Test-Path -LiteralPath $icone) { $link.IconLocation = $icone }\n"
        "$link.Save()"
    )
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                    "$ErrorActionPreference = 'Stop'\n" + script],
                   env=env, check=True, creationflags=SEM_JANELA)
    print("A LIA vai iniciar em segundo plano junto com o Windows.")
    return 0


def _redirecionar_saida_para_log():
    """Sob pythonw não há console: grava saída e erros em ~/leis-dados/lia/servidor.log."""
    log = _estado_arquivo().with_name("servidor.log")
    log.parent.mkdir(parents=True, exist_ok=True)
    arquivo = open(log, "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = arquivo
    logging.basicConfig(stream=arquivo, level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def main(argv=None):
    for fluxo in (sys.stdout, sys.stderr):
        if fluxo is not None and hasattr(fluxo, "reconfigure"):
            fluxo.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(
        description="Abre a LIA, assistente local de legislação. Por padrão o servidor roda em "
                    "segundo plano (sem janela), é reaproveitado se já estiver ativo e desliga "
                    f"sozinho {OCIOSO_MIN_PADRAO:g} min após a janela ser fechada "
                    f"({VAR_OCIOSO}=minutos; 0 desativa). Recomendado: abrir sob demanda pelo atalho.")
    parser.add_argument("--porta", type=int, default=PORTA_PADRAO)
    parser.add_argument("--host", default=HOST_PADRAO)
    parser.add_argument("--sem-navegador", action="store_true",
                        help="roda o servidor neste terminal (primeiro plano), sem abrir janela")
    parser.add_argument("--primeiro-plano", action="store_true",
                        help="roda o servidor neste terminal e abre a janela")
    parser.add_argument("--sem-janela", action="store_true",
                        help="garante o servidor em segundo plano, sem abrir a janela e sem "
                             "desligar por ociosidade (fica ativo até --parar)")
    parser.add_argument("--servir", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--ocioso-min", type=float, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--parar", action="store_true", help="desliga o servidor em segundo plano")
    parser.add_argument("--status", action="store_true", help="informa se a LIA está rodando")
    parser.add_argument("--iniciar-com-windows", action="store_true",
                        help="mantém o servidor ativo desde o logon, sem ociosidade (consome "
                             "memória o tempo todo; prefira abrir sob demanda pelo atalho)")
    parser.add_argument("--nao-iniciar-com-windows", action="store_true")
    parser.add_argument("--atalho", action="store_true")
    args = parser.parse_args(argv)
    if args.atalho:
        try:
            return _criar_atalho()
        except (OSError, subprocess.CalledProcessError):
            LOGGER.exception("Não foi possível criar o atalho da LIA.")
            return 1
    if args.iniciar_com_windows or args.nao_iniciar_com_windows:
        try:
            return _inicializacao_windows(args.iniciar_com_windows)
        except (OSError, subprocess.CalledProcessError):
            LOGGER.exception("Não foi possível ajustar a inicialização com o Windows.")
            return 1
    if args.parar:
        return _parar()
    if args.status:
        url = _url_ativa(args.porta)
        print(f"LIA rodando em {url}" if url else "A LIA não está em execução.")
        return 0 if url else 1
    if not 0 <= args.porta <= 65535:
        parser.error("A porta deve estar entre 0 e 65535.")
    if not (args.servir or args.sem_navegador or args.primeiro_plano):
        try:
            ocioso_min = None if args.sem_janela else _ocioso_min_padrao()
        except ValueError as erro:
            parser.error(str(erro))
        url = _url_ativa(args.porta) or _iniciar_em_segundo_plano(args.porta, ocioso_min)
        if not url:
            print("Não foi possível iniciar a LIA. Veja ~/leis-dados/lia/servidor.log "
                  "ou rode `python -m leis app --primeiro-plano`.", file=sys.stderr)
            return 1
        print(f"LIA rodando em segundo plano em {url}")
        if not args.sem_janela:
            _abrir_navegador(url)
        return 0
    if args.servir:
        if sys.stdout is None or os.path.basename(sys.executable).lower() == "pythonw.exe":
            _redirecionar_saida_para_log()
        args.sem_navegador = True
    for porta in range(args.porta, min(args.porta + TENTATIVAS_PORTA, 65536)):
        try:
            ocioso = args.ocioso_min * 60 if args.servir and args.ocioso_min else None
            servidor = Servidor((args.host, porta), ocioso=ocioso)
            break
        except OSError as erro:
            if erro.errno != EADDRINUSE and getattr(erro, "winerror", None) != 10048:
                LOGGER.error("Não foi possível iniciar a LIA em %s:%s: %s", args.host, porta, erro)
                return 1
    else:
        LOGGER.error("Nenhuma porta disponível a partir de %s.", args.porta)
        return 1
    host = HOST_PADRAO if args.host == "0.0.0.0" else args.host
    url = f"http://{host}:{servidor.server_port}"
    estado = _estado_arquivo()
    if args.servir:
        estado.parent.mkdir(parents=True, exist_ok=True)
        estado.write_text(json.dumps({"porta": servidor.server_port, "pid": os.getpid()}),
                          encoding="utf-8")
    with servidor:
        print(f"LIA rodando em {url}", flush=True)
        if not args.sem_navegador:
            _abrir_navegador(url)
        Thread(target=servidor.vigiar_ociosidade, daemon=True, name="lia-ociosidade").start()
        try:
            servidor.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            if args.servir:
                estado.unlink(missing_ok=True)
                print("LIA desligada.", flush=True)
    return 0
