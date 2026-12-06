"""Dossiês de pesquisa e fichas de normas em Markdown e Word."""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import date
from itertools import count
from pathlib import Path
import re
import sqlite3
import sys
import unicodedata
from urllib.parse import quote

from docx import Document
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor

from leis import config

try:
    from leis import busca as _busca
except (ImportError, SyntaxError):
    _busca = None


LIMITE_POR_ESFERA = 15
LIMITE_OUTROS_MUNICIPIOS = 5
LIMITE_ARTIGOS_POR_NORMA = 4
CORTE_RELEVANCIA = 0.25
PESO_RESULTADO_NORMA = 0.65
FATOR_BUSCA_DOSSIE = 2
CONSTITUICAO = "constituicao"
OUTROS_MUNICIPIOS = f"Outros municípios da {config.UF_FOCO}"
SECOES = (config.MUNICIPIO_FOCO_NOME, OUTROS_MUNICIPIOS,
          f"Estadual ({config.UF_FOCO})", "Federal")
AVISO_MUNICIPAL = f"As normas desta seção não se aplicam a {config.MUNICIPIO_FOCO_NOME}."
MARCADOR = "<!-- ANALISE_JURIDICA: a ser preenchida pelo assistente com base estrita nos trechos acima -->"
AVISO_JURIDICO = "Este documento não substitui parecer de advogado."
SEM_DADO = "Não informado"
SEM_RESULTADO = "Nenhuma norma encontrada."
SITUACOES = {0: "vigente", 1: "revogada", None: "desconhecida"}
COLUNAS_RESUMO = ("Título", "Esfera", "Ano", "Situação", "Link")
CARACTERES_URL = ":/?#[]@!$&'()*+,;=%"
PESQUISAS = {
    "dispositivo": """
        SELECT n.id AS norma_id, d.id AS dispositivo_id, d.artigo,
               bm25(dispositivos_fts) * n.peso AS pontuacao
        FROM dispositivos_fts
        JOIN dispositivos AS d ON d.id = dispositivos_fts.rowid
        JOIN normas AS n ON n.id = d.norma_id
        WHERE dispositivos_fts MATCH ?""",
    "norma": """
        SELECT n.id AS norma_id, NULL AS dispositivo_id,
               bm25(normas_fts) * n.peso AS pontuacao
        FROM normas_fts
        JOIN normas AS n ON n.id = normas_fts.rowid
        WHERE normas_fts MATCH ?""",
}


def _linhas(con, sql, parametros=()):
    cursor = con.cursor()
    try:
        cursor.row_factory = sqlite3.Row
        return [dict(linha) for linha in cursor.execute(sql, parametros)]
    finally:
        cursor.close()


def _buscar(con, consulta, esfera=None, limite=LIMITE_POR_ESFERA, *, uf=None,
            municipio=None, excluir_municipio=None, nivel="dispositivo"):
    if _busca is not None:
        # A busca também aceita um cursor SQLite. Isso preserva o row_factory do chamador.
        with closing(con.cursor()) as cursor:
            cursor.row_factory = sqlite3.Row
            return _busca._buscar_cascata(
                cursor, consulta, esfera=esfera, uf=uf, municipio=municipio,
                excluir_municipio=excluir_municipio, limite=limite, nivel=nivel, trechos=False,
            )

    termos = re.findall(r'[^\W_]+', consulta)
    if not termos:
        return []
    termos_fts = [f'"{termo}"' for termo in termos]
    sql = PESQUISAS[nivel]
    filtros = []
    if esfera is not None:
        sql += " AND n.esfera = ?"
        filtros.append(esfera)
    if uf is not None:
        sql += " AND n.uf = ?"
        filtros.append(uf)
    if municipio is not None:
        sql += " AND n.municipio_slug = ?"
        filtros.append(municipio)
    if excluir_municipio is not None:
        sql += " AND n.municipio_slug IS NOT ?"
        filtros.append(excluir_municipio)
    sql += " ORDER BY pontuacao, norma_id, dispositivo_id LIMIT ?"
    linhas = _linhas(con, sql, [" AND ".join(termos_fts), *filtros, limite])
    if not linhas and len(termos_fts) > 1:
        linhas = _linhas(con, sql, [" OR ".join(termos_fts), *filtros, limite])
    return [{**linha, "pontuacao": -linha["pontuacao"]} for linha in linhas]


def _normalizar(texto):
    return "".join(c for c in unicodedata.normalize("NFKD", texto.casefold())
                   if not unicodedata.combining(c))


def _titulo(norma):
    return norma["titulo"] or _referencia(norma)


def _referencia(norma):
    if norma["tipo_slug"] == CONSTITUICAO:
        return norma["titulo"] or f"Constituição {norma['esfera'].capitalize()}"
    if norma["numero"] and norma["ano"]:
        tipo = norma["tipo"] or "Norma"
        if _normalizar(tipo) == "lei ordinaria":
            tipo = "Lei"
        return f"{tipo} nº {norma['numero']}/{norma['ano']}"
    return norma["titulo"] or norma["tipo"] or f"Norma {norma['id']}"


def _artigo_formatado(norma, artigo, *, resumir=False):
    rotulo = re.sub(r"^Art\.\s*", "", artigo["rotulo"], flags=re.I).rstrip(".")
    texto = artigo["texto"]
    if resumir:
        texto = re.sub(r"^\s*(?:\*\*)?Art\.\s*\d+[º°o]?(?:\s*-\s*[A-Z]+)?"
                       r"\.?(?:\*\*)?\s*[-–—:]?\s*", "", texto, flags=re.I)
        texto = " ".join(texto.split())
        frase = re.search(r"(?<!\bArt)(?<!\bn)(?<!\binc)[.!?](?:\s|$)", texto, re.I)
        if frase:
            texto = texto[:frase.start() + 1]
    return {"rotulo": artigo["rotulo"], "texto": texto, "titulo_secao": artigo.get("titulo_secao"),
            "citacao": f"{_referencia(norma)}, art. {rotulo}"}


def _dados_norma(norma, artigos):
    return {**norma, "titulo": _titulo(norma),
            "situacao": SITUACOES[norma["revogada"]], "artigos": artigos}


def _secao(norma):
    if norma["esfera"] == "municipal":
        return SECOES[0] if norma["municipio_slug"] == config.MUNICIPIO_FOCO else SECOES[1]
    return SECOES[2] if norma["esfera"] == "estadual" else SECOES[3]


def dossie(con, tema: str, consultas: list[str] | None = None,
           limite_por_esfera=LIMITE_POR_ESFERA) -> dict:
    """Agrupa as normas e recupera o texto integral dos artigos encontrados."""
    if limite_por_esfera < 1:
        raise ValueError("O limite por esfera deve ser positivo.")
    consultas = [consulta.strip() for consulta in (tema, *(consultas or []))]
    if not all(consultas):
        raise ValueError("Informe um tema e consultas não vazias.")
    unicas = {}
    for consulta in consultas:
        unicas.setdefault(_normalizar(consulta), consulta)
    consultas = list(unicas.values())

    candidatos = {}
    prioridades = {}
    for consulta in consultas:
        for esfera, uf, municipio in (
            ("municipal", config.UF_FOCO, config.MUNICIPIO_FOCO),
            ("municipal", config.UF_FOCO, None),
            ("estadual", config.UF_FOCO, None),
            ("federal", None, None),
        ):
            outros = esfera == "municipal" and municipio is None
            excluir = config.MUNICIPIO_FOCO if outros else None
            limite_normas = min(limite_por_esfera, LIMITE_OUTROS_MUNICIPIOS) if outros else limite_por_esfera
            for nivel in PESQUISAS:
                limite = limite_normas * FATOR_BUSCA_DOSSIE
                if nivel == "dispositivo":
                    limite *= LIMITE_ARTIGOS_POR_NORMA
                for resultado in _buscar(con, consulta, esfera, limite, uf=uf, municipio=municipio,
                                         excluir_municipio=excluir, nivel=nivel):
                    id_ = resultado["norma_id"]
                    artigos = candidatos.setdefault(id_, {})
                    pontos = resultado["pontuacao"]
                    if nivel == "norma":
                        pontos *= PESO_RESULTADO_NORMA
                    elif resultado["artigo"] is not None:
                        dispositivo = resultado["dispositivo_id"]
                        artigos[dispositivo] = max(artigos.get(dispositivo, 0), pontos)
                    prioridades[id_] = max(prioridades.get(id_, 0), pontos)

    grupos = {secao: [] for secao in SECOES}
    # Lê só os metadados necessários para classificar os resultados, em lotes
    # compatíveis com o limite de parâmetros das versões antigas do SQLite.
    ids = list(candidatos)
    tamanho_lote = 500
    for inicio in range(0, len(ids), tamanho_lote):
        lote = ids[inicio:inicio + tamanho_lote]
        marcadores = ", ".join("?" for _ in lote)
        for norma in _linhas(con, f"""
            SELECT id, esfera, municipio_slug, tipo_slug FROM normas
            WHERE id IN ({marcadores}) AND (esfera = 'federal' OR uf = ?)
        """, (*lote, config.UF_FOCO)):
            grupos[_secao(norma)].append(norma)
    secoes = {}
    for secao, grupo in grupos.items():
        if secao == OUTROS_MUNICIPIOS and not grupo:
            continue
        grupo.sort(key=lambda n: (-prioridades[n["id"]], n["tipo_slug"] != CONSTITUICAO,
                                  n["id"]))
        secoes[secao] = []
        corte = prioridades[grupo[0]["id"]] * CORTE_RELEVANCIA if grupo else 0
        limite = limite_por_esfera
        if secao == OUTROS_MUNICIPIOS:
            limite = min(limite, LIMITE_OUTROS_MUNICIPIOS)
        for item in grupo[:limite]:
            if prioridades[item["id"]] < corte:
                break
            norma = _linhas(con, """
                SELECT id, titulo, esfera, municipio, tipo, tipo_slug, numero, ano, ementa, fonte, revogada
                FROM normas WHERE id = ?
            """, (item["id"],))[0]
            artigos = _artigos_relevantes(con, norma, candidatos[norma["id"]])
            secoes[secao].append(_dados_norma(norma, artigos))

    meta = {item["chave"]: item["valor"] for item in _linhas(con, "SELECT chave, valor FROM meta")}
    arquivo = next(banco["file"] for banco in _linhas(con, "PRAGMA database_list") if banco["name"] == "main")
    return {"tema": tema, "data": date.today().isoformat(), "consultas": consultas,
            "base": arquivo or "SQLite em memória",
            "indexado_em": meta.get("indexado_em") or meta.get("ultima_indexacao") or SEM_DADO,
            "secoes": secoes, "lacunas": [secao for secao, itens in secoes.items() if not itens]}


def _artigos_relevantes(con, norma, resultados):
    ids = sorted(resultados, key=lambda id_: (-resultados[id_], id_))[:LIMITE_ARTIGOS_POR_NORMA]
    if not ids:
        return []
    marcadores = ", ".join("?" for _ in ids)
    artigos = _linhas(con, f"""
        SELECT id, rotulo, titulo_secao, texto FROM dispositivos
        WHERE artigo IS NOT NULL AND id IN ({marcadores})
    """, ids)
    por_id = {artigo["id"]: artigo for artigo in artigos}
    return [_artigo_formatado(norma, por_id[id_]) for id_ in ids if id_ in por_id]


def ficha_norma(con, norma_id) -> dict:
    """Retorna os dados da norma e a primeira frase de cada artigo."""
    linhas = _linhas(con, "SELECT * FROM normas WHERE id = ?", (norma_id,))
    if not linhas:
        raise LookupError(f"Norma não encontrada: {norma_id}")
    norma = linhas[0]
    artigos = _linhas(con, """
        SELECT rotulo, titulo_secao, texto FROM dispositivos
        WHERE norma_id = ? AND artigo IS NOT NULL ORDER BY ordem
    """, (norma_id,))
    return _dados_norma(norma, [_artigo_formatado(norma, a, resumir=True) for a in artigos])


def _blocos(dados):
    """Mantém texto, ordem e citações iguais nos dois formatos."""
    if "secoes" not in dados:
        yield "titulo", dados["titulo"]
        yield from _blocos_norma(dados, ficha=True)
        return
    yield "titulo", f"Dossiê de pesquisa — {dados['tema']}"
    yield "texto", f"Data do relatório: {dados['data']}"
    yield "texto", f"Consultas usadas: {'; '.join(dados['consultas'])}"
    yield "texto", f"Base consultada: {dados['base']}"
    yield "texto", f"Data da indexação: {dados['indexado_em']}"
    for secao, normas in dados["secoes"].items():
        yield "secao", secao
        if secao == OUTROS_MUNICIPIOS:
            yield "texto", AVISO_MUNICIPAL
        if not normas:
            yield "texto", SEM_RESULTADO
        for norma in normas:
            yield "subsecao", norma["titulo"]
            yield from _blocos_norma(norma)
    yield "secao", "Lacunas"
    if dados["lacunas"]:
        for secao in dados["lacunas"]:
            yield "item", f"Sem resultados em {secao}."
    else:
        yield "texto", "Todas as esferas pesquisadas retornaram resultados."
    yield "secao", "Análise jurídica"
    yield "texto", MARCADOR
    yield "texto", AVISO_JURIDICO


def _blocos_norma(norma, *, ficha=False):
    yield "texto", f"Situação: {norma['situacao']}"
    if ficha:
        for chave, rotulo in (("esfera", "Esfera"), ("uf", "UF"), ("municipio", "Município"),
                              ("tipo", "Tipo"), ("numero", "Número"), ("data", "Data"),
                              ("ano", "Ano")):
            if norma[chave] is not None:
                yield "texto", f"{rotulo}: {norma[chave]}"
    yield "fonte", norma["fonte"]
    yield "texto", f"Ementa: {norma['ementa'] or SEM_DADO}"
    if ficha:
        yield "secao", "Sumário de artigos"
    if not norma["artigos"]:
        yield "texto", "Nenhum artigo indexado." if ficha else "Nenhum artigo correspondente à consulta."
    for artigo in norma["artigos"]:
        yield "citacao", (artigo["citacao"], norma["fonte"])
        if artigo.get("titulo_secao"):
            yield "italico", artigo["titulo_secao"]
        yield from _blocos_artigo(artigo["texto"])


_ROTULO_ISOLADO = re.compile(
    r"^([ \t]*(?:\*\*)?Art\.[ \t]*\d+[º°o]?(?:[ \t]*-[ \t]*[A-Z]+)?"
    r"\.?(?:\*\*)?\.?[ \t]*[-–—:]?)[ \t]*\n\s*(?=[^\s#§])", re.I,
)
_CABECALHO_ARTIGO = re.compile(r"^[ \t]*#{1,6}[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$", re.M)


def _blocos_artigo(texto):
    texto = texto.replace("\r\n", "\n")
    texto = _ROTULO_ISOLADO.sub(lambda m: m[1].rstrip() + " ", texto, count=1)
    partes = _CABECALHO_ARTIGO.split(texto)
    for indice, parte in enumerate(partes):
        if parte.strip():
            yield ("italico" if indice % 2 else "artigo"), parte.strip()


def _url(fonte):
    if fonte and fonte.lower().startswith(("https://", "http://")):
        return fonte
    return None


def _salvar(caminho, escrever):
    caminho = Path(caminho)
    caminho.parent.mkdir(parents=True, exist_ok=True)
    for indice in count(1):
        destino = caminho if indice == 1 else caminho.with_stem(f"{caminho.stem}-{indice}")
        try:
            arquivo = destino.open("xb")
        except FileExistsError:
            continue
        try:
            with arquivo:
                escrever(arquivo)
        except BaseException:
            destino.unlink()
            raise
        return destino


def exportar_md(dados, caminho) -> Path:
    """Grava Markdown em UTF-8 e retorna o caminho efetivamente criado."""
    cabecalhos = {"titulo": "#", "secao": "##", "subsecao": "###", "item": "-"}
    linhas = []
    for tipo, texto in _blocos(dados):
        if tipo in cabecalhos:
            texto = f"{cabecalhos[tipo]} {texto}"
        elif tipo == "italico":
            texto = "*" + texto.replace("*", r"\*").replace("_", r"\_") + "*"
        elif tipo == "citacao":
            citacao, fonte = texto
            url = _url(fonte)
            texto = f"*{citacao}*"
            if url:
                texto += f" — [Fonte](<{quote(url, safe=CARACTERES_URL)}>)"
        elif tipo == "fonte":
            url = _url(texto)
            texto = (f"Fonte: [Consultar fonte](<{quote(url, safe=CARACTERES_URL)}>)"
                     if url else f"Fonte: {texto or SEM_DADO}")
        linhas.append(texto)
    conteudo = ("\n\n".join(linhas) + "\n").encode("utf-8")
    return _salvar(caminho, lambda arquivo: arquivo.write(conteudo))


def _link(paragrafo, fonte, rotulo="Consultar fonte"):
    url = _url(fonte)
    if not url:
        paragrafo.add_run(fonte or SEM_DADO)
        return
    link = OxmlElement("w:hyperlink")
    relacao = paragrafo.part.relate_to(url, RELATIONSHIP_TYPE.HYPERLINK, is_external=True)
    link.set(qn("r:id"), relacao)
    run = paragrafo.add_run(rotulo)
    run.font.color.rgb = RGBColor.from_string("174A7E")
    run.underline = True
    link.append(run._element)
    paragrafo._p.append(link)


def _tabela(doc, normas):
    doc.add_paragraph("Normas encontradas", style="Caption")
    tabela = doc.add_table(rows=1, cols=len(COLUNAS_RESUMO))
    tabela.style = "Table Grid"
    tabela.autofit = False
    larguras = (2.15, 1.1, 0.55, 1.25, 1.45)
    for coluna, largura in zip(tabela.columns, larguras):
        coluna.width = Inches(largura)
    cabecalho = tabela.rows[0]
    cabecalho._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
    for celula, rotulo in zip(cabecalho.cells, COLUNAS_RESUMO):
        run = celula.paragraphs[0].add_run(rotulo)
        run.bold = True
        celula.paragraphs[0].paragraph_format.keep_with_next = True
    for norma in normas:
        celulas = tabela.add_row().cells
        valores = (norma["titulo"], norma["esfera"].capitalize(),
                   str(norma["ano"] or SEM_DADO), norma["situacao"])
        for celula, valor in zip(celulas, valores):
            celula.text = valor
        _link(celulas[-1].paragraphs[0], norma["fonte"])


def exportar_docx(dados, caminho) -> Path:
    """Grava Word com títulos nativos, citações em itálico e fontes clicáveis."""
    doc = Document()
    doc.core_properties.title = dados.get("tema") or dados["titulo"]
    secao = doc.sections[0]
    secao.page_width = Inches(8.5)
    secao.left_margin = secao.right_margin = Inches(1)
    for nome, tamanho in (("Normal", 12), ("Title", 18), ("Heading 1", 15),
                          ("Heading 2", 13), ("Caption", 11)):
        estilo = doc.styles[nome]
        estilo.font.name = "Times New Roman"
        estilo.font.size = Pt(tamanho)
        estilo.font.color.rgb = RGBColor.from_string("000000")
        fontes = estilo.element.get_or_add_rPr().rFonts
        for chave in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme"):
            fontes.attrib.pop(qn(f"w:{chave}"), None)
    for borda in doc.styles["Title"].element.xpath("./w:pPr/w:pBdr/w:bottom"):
        borda.set(qn("w:val"), "nil")
    normal = doc.styles["Normal"].paragraph_format
    normal.line_spacing = 1.1
    normal.space_after = Pt(6)
    grupos = dados.get("secoes")
    normas = [norma for grupo in grupos.values() for norma in grupo] if grupos else []
    tem_tabela = bool(normas)
    for tipo, texto in _blocos(dados):
        if tipo == "titulo":
            doc.add_heading(texto, 0)
        elif tipo == "secao":
            if tem_tabela:
                _tabela(doc, normas)
                tem_tabela = False
            doc.add_heading(texto, 1)
        elif tipo == "subsecao":
            doc.add_heading(texto, 2)
        elif tipo == "item":
            doc.add_paragraph(texto, style="List Bullet")
        elif tipo == "italico":
            doc.add_paragraph().add_run(texto).italic = True
        elif tipo == "fonte":
            _link(doc.add_paragraph("Fonte: "), texto)
        elif tipo == "citacao":
            citacao, fonte = texto
            paragrafo = doc.add_paragraph()
            paragrafo.paragraph_format.keep_with_next = True
            paragrafo.add_run(citacao).italic = True
            if _url(fonte):
                paragrafo.add_run(" — ")
                _link(paragrafo, fonte, "Fonte")
        elif tipo == "artigo":
            for bloco in re.split(r"\n\s*\n", texto):
                paragrafo = doc.add_paragraph()
                for indice, trecho in enumerate(re.split(r"\*\*(.+?)\*\*", bloco)):
                    paragrafo.add_run(trecho).bold = bool(indice % 2)
        else:
            doc.add_paragraph(texto)
    return _salvar(caminho, doc.save)


def _obter_id(con, ref):
    if ref.isdecimal():
        return int(ref)
    if _busca is not None:
        norma = _busca.obter_norma(con, ref)
        if norma:
            return norma.get("id", norma.get("norma_id"))

    texto = _normalizar(ref)
    if re.fullmatch(r"constituicao(?:\s+(?:federal|estadual))?(?:\s+art\.?\s+\S+)?", texto):
        esfera = "estadual" if "estadual" in texto else "federal"
        normas = _linhas(con, """SELECT id FROM normas WHERE tipo_slug = ? AND esfera = ?
                                 AND (esfera = 'federal' OR uf = ?)""",
                         (CONSTITUICAO, esfera, config.UF_FOCO))
    else:
        partes = re.fullmatch(r"(?:(.*?)\s+)?([\d.]+)\s*/\s*(\d{4})(?:\s+(.*))?", texto)
        if not partes:
            raise LookupError(f"Norma não encontrada: {ref}")
        tipo, numero, ano, municipio = partes.groups()
        normas = _linhas(con, """SELECT id, tipo, esfera, municipio_slug FROM normas
                                 WHERE replace(numero, '.', '') = ? AND ano = ?""",
                         (numero.replace(".", ""), int(ano)))
        if municipio:
            normas = [n for n in normas if n["municipio_slug"] == _slug(municipio)]
        if tipo == "lei municipal":
            normas = [n for n in normas if n["esfera"] == "municipal"]
        elif tipo and tipo != "lei":
            tipo = "lei complementar" if tipo == "lc" else tipo
            normas = [n for n in normas if _normalizar(n["tipo"] or "") == tipo]
    if len(normas) != 1:
        mensagem = "Referência ambígua" if normas else "Norma não encontrada"
        raise LookupError(f"{mensagem}: {ref}")
    return normas[0]["id"]


def _slug(texto):
    return re.sub(r"[^a-z0-9]+", "-", _normalizar(texto)).strip("-")


def main(argv: list[str] | None = None) -> int:
    for fluxo in (sys.stdout, sys.stderr):
        if hasattr(fluxo, "reconfigure"):
            fluxo.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    entrada = parser.add_mutually_exclusive_group(required=True)
    entrada.add_argument("tema", nargs="?")
    entrada.add_argument("--norma", metavar="REF")
    parser.add_argument("--consulta", action="append")
    parser.add_argument("--formato", choices=("md", "docx", "ambos"), default="md")
    parser.add_argument("--saida", type=Path, default=config.SAIDAS, metavar="DIR")
    args = parser.parse_args(argv)
    if args.norma and args.consulta:
        parser.error("--consulta exige um tema.")
    try:
        with closing(sqlite3.connect(config.DB.resolve().as_uri() + "?mode=ro", uri=True)) as con:
            con.row_factory = sqlite3.Row
            if args.norma:
                dados = ficha_norma(con, _obter_id(con, args.norma.strip()))
                nome = dados["titulo"]
            else:
                dados = dossie(con, args.tema, args.consulta)
                nome = dados["tema"]
        base = args.saida / f"{date.today().isoformat()}_{_slug(nome) or 'relatorio'}"
        if args.formato in ("md", "ambos"):
            print(exportar_md(dados, base.with_suffix(".md")))
        if args.formato in ("docx", "ambos"):
            print(exportar_docx(dados, base.with_suffix(".docx")))
    except (sqlite3.Error, LookupError, OSError, ValueError) as erro:
        print(f"Não foi possível gerar o relatório. {erro}", file=sys.stderr)
        return 1
    return 0
