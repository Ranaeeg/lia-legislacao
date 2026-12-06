"""Indexa normas em Markdown e seus dispositivos em SQLite."""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import sqlite3
import stat
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from . import config


_LOG = logging.getLogger(__name__)
_LOTE = 2000
_PROGRESSO_A_CADA = 1000
_ANO_CONSTITUICAO_FEDERAL = 1988
_CONSTITUICAO = "constituicao"
_FRONTEIRA = "---"
_ESCALARES = {"true": True, "false": False, "null": None}
_ESFERAS = {"federal": "federal", "estaduais": "estadual", "municipais": "municipal"}
_SECAO = re.compile(r"^[ \t]{0,3}(?P<marcas>#{1,6})[ \t]+(?P<titulo>.+?)(?:[ \t]+#+)?[ \t]*$")
_NIVEIS_ESTRUTURAIS = {
    nome: nivel for nivel, nome in enumerate(("parte", "livro", "título", "capítulo", "seção", "subseção"))
}
_NUMERO_ROMANO = r"(?=[IVXLCDM])M{0,4}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})"
_ROTULO_ESTRUTURAL = re.compile(
    rf"(?P<tipo>{'|'.join(_NIVEIS_ESTRUTURAIS)})"
    rf"(?:[ \t]+(?:(?:{_NUMERO_ROMANO}|\d+)(?:-[A-Z])?|únic[oa]|(?P<qualificador>geral|especial)))?"
    r"(?P<descricao>[ \t]*[—–:-][ \t]*\S.*)?",
    re.IGNORECASE,
)
_NEGRITO = re.compile(r"\*\*(.+?)\*\*|__(.+?)__")
_ITEM = re.compile(r"^(?:§|parágrafo\b|[ivxlcdm]+[ \t]*[-–—.)]|[a-z0-9]+[ \t]*\))", re.IGNORECASE)
_INICIO_DESCRICAO = re.compile(r"^(?:Da|Das|De|Do|Dos)[ \t]+")
_ARTIGO = re.compile(
    r"^[ \t]*(?:\*\*|__)?art(?:\*\*|__)?\.[ \t]*"
    r"(?:\*\*|__)?[ \t]*(?P<numero>[0-9]+)(?P<ordinal>[º°o])?"
    r"(?P<sufixo>[-–][a-z])?(?=$|[ \t.*_:),;\-–—])",
    re.IGNORECASE,
)
_FONTE_CONSTITUICAO = re.compile(r"^>\s*Fonte:\s*\[[^\]\n]+\]\((https?://[^)\s]+)\)", re.MULTILINE)
_CAMPOS_NORMA = (
    "raiz", "esfera", "uf", "municipio", "municipio_slug", "tipo", "tipo_slug",
    "numero", "ano", "data", "titulo", "ementa", "revogada", "situacao", "fonte",
    "urn", "texto", "peso", "sha256", "indexado_em",
)
_INSERIR_NORMA = (
    f"INSERT INTO normas (caminho, {', '.join(_CAMPOS_NORMA)}) "
    f"VALUES (:caminho, {', '.join(':' + campo for campo in _CAMPOS_NORMA)})"
)
_ATUALIZAR_NORMA = (
    f"UPDATE normas SET {', '.join(campo + '=:' + campo for campo in _CAMPOS_NORMA)} WHERE id=:id"
)
_INSERIR_DISPOSITIVO = """
    INSERT INTO dispositivos (norma_id, ordem, rotulo, artigo, titulo_secao, texto)
    VALUES (:norma_id, :ordem, :rotulo, :artigo, :titulo_secao, :texto)
"""


def parse_markdown(texto: str) -> tuple[dict, str]:
    """Lê o cabeçalho de chaves e escalares simples e devolve o corpo Markdown."""
    texto = texto.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    linhas = texto.splitlines(keepends=True)
    if not linhas or linhas[0].rstrip() != _FRONTEIRA:
        return {}, texto

    cab = {}
    for indice, linha in enumerate(linhas[1:], 1):
        if linha.rstrip() == _FRONTEIRA:
            return cab, "".join(linhas[indice + 1:])
        chave, separador, valor = linha.strip().partition(":")
        if not separador or not chave or chave.startswith("#"):
            continue
        valor = valor.strip()
        if valor.startswith('"') and valor.endswith('"') and len(valor) >= 2:
            try:
                valor = json.loads(valor)
            except json.JSONDecodeError:
                # As fontes também têm strings entre aspas com aspas internas literais.
                valor = valor[1:-1]
        elif valor.startswith("'") and valor.endswith("'") and len(valor) >= 2:
            valor = valor[1:-1].replace("''", "'")
        else:
            valor = _ESCALARES.get(valor.lower(), valor)
        cab[chave.strip()] = valor
    return {}, texto


def _sem_negrito(titulo: str) -> str:
    return _NEGRITO.sub(lambda marca: marca[1] or marca[2], titulo).strip()


def _descricao_estrutural(titulo: str, marcado: bool) -> bool:
    return (
        bool(titulo)
        and not _ITEM.match(titulo)
        and not titulo.startswith(('"', "'", "“", "‘", ">"))
        and not titulo.endswith((".", ",", ";", ":", "!", "?"))
        and (marcado or titulo.isupper() or titulo.istitle() or _INICIO_DESCRICAO.match(titulo))
    )


def dividir_dispositivos(corpo: str) -> list[dict]:
    """Separa artigos e atribui a cada um a hierarquia que o antecede."""
    dispositivos = []
    estrutura = {}
    secoes_markdown = {}
    rotulo_pendente = None
    atual = dict(ordem=0, rotulo="Preâmbulo", artigo=None, titulo_secao=None)
    linhas = []
    ordem = 0
    for linha in corpo.splitlines(keepends=True):
        conteudo = linha.strip()
        if not conteudo:
            linhas.append(linha)
            continue

        # A âncora mantém citações iniciadas por aspas no artigo que as introduz.
        artigo = _ARTIGO.match(conteudo)
        if artigo:
            texto = "".join(linhas).strip()
            if texto:
                dispositivos.append(dict(atual, texto=texto))
            numero = artigo["numero"]
            ordinal = "º" if artigo["ordinal"] else ""
            sufixo = "-" + artigo["sufixo"][1:].upper() if artigo["sufixo"] else ""
            ordem += 1
            secao = " / ".join((*estrutura.values(), *secoes_markdown.values())) or None
            atual = dict(ordem=ordem, rotulo=f"Art. {numero}{ordinal}{sufixo}",
                         artigo=f"{numero}{sufixo}", titulo_secao=secao)
            linhas = [linha]
            rotulo_pendente = None
            continue

        cabecalho = _SECAO.match(linha.rstrip("\r\n"))
        titulo_bruto = cabecalho["titulo"] if cabecalho else conteudo
        titulo = _sem_negrito(titulo_bruto)
        rotulo = _ROTULO_ESTRUTURAL.fullmatch(titulo)
        if rotulo:
            nivel = _NIVEIS_ESTRUTURAIS[rotulo["tipo"].lower()]
            estrutura = {chave: valor for chave, valor in estrutura.items() if chave < nivel}
            estrutura[nivel] = titulo
            secoes_markdown.clear()
            rotulo_pendente = None if rotulo["descricao"] or rotulo["qualificador"] else nivel
        elif rotulo_pendente is not None and _descricao_estrutural(titulo, bool(cabecalho) or titulo != titulo_bruto):
            estrutura[rotulo_pendente] += " — " + titulo
            rotulo_pendente = None
        elif cabecalho:
            nivel = len(cabecalho["marcas"])
            secoes_markdown = {chave: valor for chave, valor in secoes_markdown.items() if chave < nivel}
            secoes_markdown[nivel] = titulo
            rotulo_pendente = None
        else:
            rotulo_pendente = None
            linhas.append(linha)
            continue

        if not ordem:
            linhas.append(linha)

    texto = "".join(linhas).strip()
    if texto:
        dispositivos.append(dict(atual, texto=texto))
    return dispositivos


def classificar(caminho_rel: str, cab: dict) -> dict:
    """Deriva a jurisdição e o tipo pelo layout da fonte."""
    caminho = PurePosixPath(caminho_rel.replace("\\", "/"))
    partes = caminho.parts
    if caminho.as_posix() == f"{_CONSTITUICAO}.md":
        return dict(esfera="federal", uf=None, municipio=None, municipio_slug=None,
                    tipo="Constituição Federal", tipo_slug=_CONSTITUICAO,
                    ano=_ANO_CONSTITUICAO_FEDERAL, peso=config.PESOS[_CONSTITUICAO])
    esfera = _ESFERAS.get(partes[0]) if partes else None
    if esfera is None:
        raise ValueError(f"Caminho de norma fora do layout conhecido: {caminho_rel}")
    indice_tipo = {"federal": 1, "estadual": 2, "municipal": 3}[esfera]
    if len(partes) <= indice_tipo + 1:
        raise ValueError(f"Caminho de norma sem a pasta do tipo: {caminho_rel}")
    uf = partes[1] if esfera != "federal" else None
    municipio_slug = partes[2] if esfera == "municipal" else None
    municipio = None
    prioridade = esfera
    if municipio_slug:
        if municipio_slug == config.MUNICIPIO_FOCO and uf == config.UF_FOCO:
            prioridade = "municipal_foco"
            municipio = config.MUNICIPIO_FOCO_NOME
        municipio = cab.get("municipio") or municipio or municipio_slug.replace("-", " ").title()
    tipo_slug = partes[indice_tipo]
    tipo = cab.get("tipo")
    if esfera == "estadual" and tipo_slug == _CONSTITUICAO:
        tipo = "Constituição Estadual"
    ano = None
    for candidato in (*partes[indice_tipo + 1:-1], str(cab.get("data"))[:4]):
        if re.fullmatch(r"[0-9]{4}", candidato):
            ano = int(candidato)
            break
    return dict(esfera=esfera, uf=uf, municipio=municipio, municipio_slug=municipio_slug,
                tipo=tipo, tipo_slug=tipo_slug, ano=ano, peso=config.PESOS[prioridade])


def _no_recorte(caminho: str, pastas: tuple[str, ...]) -> bool:
    return any(caminho == pasta or caminho.startswith(pasta + "/") for pasta in pastas)


def _arquivos(raiz: Path, pastas: tuple[str, ...], avisar):
    for pasta in pastas:
        inicio = raiz / pasta
        try:
            modo = inicio.stat().st_mode
        except FileNotFoundError:
            continue
        except OSError as erro:
            avisar(erro)
            continue
        if stat.S_ISREG(modo) and inicio.suffix.lower() == ".md":
            yield inicio
        if stat.S_ISDIR(modo):
            for pasta_atual, dirs, arquivos in os.walk(inicio, onerror=avisar):
                dirs[:] = sorted(d for d in dirs if not d.startswith("_"))
                for nome in sorted(arquivos):
                    if Path(nome).suffix.lower() == ".md":
                        yield Path(pasta_atual) / nome


def _dados_norma(caminho, raiz, dado, sha256, instante):
    cab, corpo = parse_markdown(dado.decode("utf-8"))
    classe = classificar(caminho, cab)
    titulo = cab.get("titulo")
    fonte = cab.get("fonte")
    if classe["tipo_slug"] == _CONSTITUICAO and classe["esfera"] == "federal":
        primeira_linha = corpo.partition("\n")[0]
        cabecalho = _SECAO.match(primeira_linha)
        referencia = _FONTE_CONSTITUICAO.search(corpo)
        titulo = titulo or (cabecalho["titulo"] if cabecalho else classe["tipo"])
        fonte = fonte or (referencia[1] if referencia else None)
    revogada = cab.get("revogada")
    if isinstance(revogada, str):
        revogada = _ESCALARES.get(revogada.lower())
    return dict(
        classe, caminho=caminho, raiz=raiz, texto=corpo, sha256=sha256, indexado_em=instante,
        numero=cab.get("numero"), data=cab.get("data"), titulo=titulo, ementa=cab.get("ementa"),
        revogada=int(revogada) if isinstance(revogada, bool) else None,
        situacao=cab.get("situacao"), fonte=fonte, urn=cab.get("urn"),
    )


def _gravar_lote(con, lote, estatisticas):
    with con:
        for anterior, norma, dispositivos in lote:
            if anterior is None:
                norma_id = con.execute(_INSERIR_NORMA, norma).lastrowid
                estatisticas["novos"] += 1
            else:
                norma_id = anterior
                con.execute(_ATUALIZAR_NORMA, dict(norma, id=norma_id))
                con.execute("DELETE FROM dispositivos WHERE norma_id=?", (norma_id,))
                estatisticas["atualizados"] += 1
            con.executemany(_INSERIR_DISPOSITIVO, (dict(d, norma_id=norma_id) for d in dispositivos))


def indexar(db_path, raizes: dict[str, Path], pastas=config.PASTAS_INDEXADAS,
            completo=False, progresso=True) -> dict:
    """Atualiza o recorte solicitado e devolve contagens da execução e do banco."""
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    caminhos = (PurePosixPath(str(pasta).replace("\\", "/")) for pasta in pastas)
    recorte = tuple(p.as_posix() for p in caminhos if not any(parte.startswith("_") for parte in p.parts))
    esquema = config.SCHEMA.read_text(encoding="utf-8")
    instante = datetime.now(timezone.utc).isoformat(timespec="seconds")
    estatisticas = dict(processados=0, novos=0, atualizados=0, inalterados=0, removidos=0, erros=0)
    vistos = set()
    falhas_varredura = set()
    lote = []
    with closing(sqlite3.connect(db_path)) as con:
        con.execute("PRAGMA journal_mode=WAL").fetchone()
        con.execute("PRAGMA synchronous=NORMAL")
        con.executescript(esquema)
        anteriores = {
            caminho: (norma_id, raiz, sha256)
            for norma_id, caminho, raiz, sha256 in con.execute("SELECT id, caminho, raiz, sha256 FROM normas")
        }
        # O esquema tem um único registro por caminho, mesmo quando as raízes coincidem.
        for nome in sorted(raizes, key=lambda nome: nome != "extra"):
            raiz = Path(raizes[nome])

            def avisar(erro):
                falhas_varredura.add(nome)
                estatisticas["erros"] += 1
                _LOG.warning("Falha ao varrer a raiz %s: %s", raiz, erro)

            for arquivo in _arquivos(raiz, recorte, avisar):
                caminho = arquivo.relative_to(raiz).as_posix()
                if caminho in vistos:
                    continue
                vistos.add(caminho)
                estatisticas["processados"] += 1
                if progresso and estatisticas["processados"] % _PROGRESSO_A_CADA == 0:
                    print(f"{estatisticas['processados']} arquivos examinados.", file=sys.stderr, flush=True)
                try:
                    dado = arquivo.read_bytes()
                    sha256 = hashlib.sha256(dado).hexdigest()
                    norma_id, raiz_anterior, hash_anterior = anteriores.get(caminho, (None, None, None))
                    if not completo and (raiz_anterior, hash_anterior) == (nome, sha256):
                        estatisticas["inalterados"] += 1
                        continue
                    norma = _dados_norma(caminho, nome, dado, sha256, instante)
                except (OSError, ValueError) as erro:
                    estatisticas["erros"] += 1
                    _LOG.warning("Arquivo ignorado (%s): %s", caminho, erro)
                    continue
                lote.append((norma_id, norma, dividir_dispositivos(norma["texto"])))
                if len(lote) >= _LOTE:
                    _gravar_lote(con, lote, estatisticas)
                    lote.clear()
        if lote:
            _gravar_lote(con, lote, estatisticas)

        removidos = [
            (norma_id,) for caminho, (norma_id, raiz, _) in anteriores.items()
            if caminho not in vistos and raiz in raizes and raiz not in falhas_varredura
            and _no_recorte(caminho, recorte)
        ]
        with con:
            con.executemany("DELETE FROM normas WHERE id=?", removidos)
            estatisticas["removidos"] = len(removidos)
            estatisticas["normas"] = con.execute("SELECT COUNT(*) FROM normas").fetchone()[0]
            estatisticas["dispositivos"] = con.execute("SELECT COUNT(*) FROM dispositivos").fetchone()[0]
            meta = dict(estatisticas, indexado_em=instante)
            con.executemany("INSERT OR REPLACE INTO meta (chave, valor) VALUES (?, ?)",
                            ((chave, str(valor)) for chave, valor in meta.items()))
            con.execute("INSERT INTO normas_fts(normas_fts) VALUES('optimize')")
    return estatisticas


def main(argv: list[str]) -> int:
    """Executa o subcomando indexar."""
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="leis indexar", description="Indexa normas em Markdown.")
    parser.add_argument("--completo", action="store_true", help="Reindexa também arquivos inalterados.")
    parser.add_argument("--db", type=Path, default=config.DB, help="Caminho do banco SQLite.")
    parser.add_argument("--fonte", type=Path, default=config.FONTE, help="Raiz do repositório-fonte.")
    parser.add_argument("--extra", type=Path, default=config.EXTRA, help="Raiz das normas importadas.")
    args = parser.parse_args(argv)
    try:
        estatisticas = indexar(args.db, {"fonte": args.fonte, "extra": args.extra}, completo=args.completo)
    except (OSError, sqlite3.Error) as erro:
        print(f"Falha na indexação: {erro}", file=sys.stderr)
        return 1
    print("Indexação concluída. " + ", ".join(f"{valor} {chave}" for chave, valor in estatisticas.items()) + ".")
    return 0
