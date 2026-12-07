"""Busca no índice SQLite e consulta direta de normas e artigos."""

from __future__ import annotations

import argparse
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import sys
import unicodedata

from . import config


_ESFERAS = ("federal", "estadual", "municipal")
_STOPWORDS = frozenset("""
    de da do das dos a o as os e em no na nos nas para por com que um uma sobre
    ao aos à às se ou é uns umas pelo pela pelos pelas num numa nuns numas
    entre até sem sob após como seu sua seus suas
""".split())
_PALAVRA = r"[^\W_]+"
_PARTES_CONSULTA = re.compile(rf'"([^"]*)"|({_PALAVRA})(\*)?')
_TRECHO = ("[[", "]]", "…", 32)
_DISTANCIA_NEAR = 10
_PESOS_CASCATA = (1.0, 0.72, 0.48, 0.16)
_AJUSTE_BM25 = 0.30
_BONUS_NORMA = 0.38
_PESO_SECAO = 1.25
_MINIMO_CANDIDATOS = 64
_FATOR_CANDIDATOS = 2
_CABECALHO_MD = re.compile(r"^[ \t]*#{1,6}[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$", re.M)

_CAMPOS_NORMA = """
    n.id AS norma_id, n.titulo, n.esfera, n.municipio, n.tipo, n.numero,
    n.ano, n.data, n.ementa, n.fonte, n.revogada, n.tipo_slug, n.municipio_slug, n.peso
"""
_BUSCA_POR_NIVEL = {
    "dispositivo": f"""
        SELECT {_CAMPOS_NORMA}, d.id AS dispositivo_id, d.rotulo, d.artigo,
               d.titulo_secao, d.ordem, d.texto AS texto_artigo,
               CASE WHEN ? THEN snippet(dispositivos_fts, -1, ?, ?, ?, ?) END AS trecho,
               -bm25(dispositivos_fts) * n.peso AS pontuacao
        FROM dispositivos_fts
        JOIN dispositivos d ON d.id = dispositivos_fts.rowid
        JOIN normas n ON n.id = d.norma_id
        WHERE dispositivos_fts MATCH ?
    """,
    "norma": f"""
        SELECT {_CAMPOS_NORMA},
               CASE WHEN ? THEN snippet(normas_fts, -1, ?, ?, ?, ?) END AS trecho,
               -bm25(normas_fts) * n.peso AS pontuacao
        FROM normas_fts
        JOIN normas n ON n.id = normas_fts.rowid
        WHERE normas_fts MATCH ?
    """,
}

_TIPO_ORDINARIA = "leis-ordinarias"
_REF_TIPOS = {
    "lei": _TIPO_ORDINARIA,
    "lei ordinaria": _TIPO_ORDINARIA,
    "lc": "leis-complementares",
    "lei complementar": "leis-complementares",
    "decreto-lei": "decretos-lei",
    "decreto lei": "decretos-lei",
}
_TIPO_NUMERADO = "|".join(re.escape(tipo) for tipo in sorted(_REF_TIPOS, key=len, reverse=True))
_REF_NUMERADA = re.compile(
    rf"(?P<tipo>{_TIPO_NUMERADO})\s+"
    rf"(?:(?P<esfera>{'|'.join(_ESFERAS)})\s+)?"
    r"(?:n(?:\.?[º°o]|\.)\s*)?(?P<numero>[0-9]+(?:\.[0-9]+)*)"
    r"\s*(?:/|\sde\s+)\s*(?P<ano>[0-9]{4})(?:\s+(?P<municipio>.+))?"
)
_REF_CF = re.compile(r"(?:cf|constituicao(?: federal)?)")
_REF_ORGANICA = re.compile(r"lei organica(?:\s+(?:de\s+)?(?P<municipio>.+))?")
_REF_ARTIGO = re.compile(r"\s+art(?:igo)?\.?\s*(?P<artigo>[0-9].*)$", re.IGNORECASE)
_NUMERO_ARTIGO = re.compile(r"(?:art(?:igo)?\.?\s*)?([0-9]+)\.?[º°]?(?:\s*-\s*([a-z]+))?\.?", re.IGNORECASE)

_MENSAGEM_SEM_RESULTADOS = "Nenhum resultado encontrado."
_MENSAGEM_NORMA_AUSENTE = "Norma não encontrada."
_MENSAGEM_ARTIGO_AUSENTE = "Artigo não encontrado."
_MENSAGEM_BANCO = "Não foi possível consultar o índice de legislação."
_MENSAGEM_LIMITE = "O limite deve ser maior ou igual a zero."


def conectar(db_path=None) -> sqlite3.Connection:
    """Abre o índice para leitura com acesso às colunas pelo nome."""
    caminho = Path(config.DB if db_path is None else db_path)
    con = sqlite3.connect(f"{caminho.resolve().as_uri()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _termos_fts(texto):
    termos = []
    for parte in _PARTES_CONSULTA.finditer(unicodedata.normalize("NFC", texto)):
        frase, palavra, prefixo = parte.groups()
        if frase is not None:
            palavras = re.findall(_PALAVRA, frase)
            if palavras:
                termos.append('"' + " ".join(palavras) + '"')
        elif palavra.casefold() not in _STOPWORDS:
            termos.append(f'"{palavra}"' + (prefixo or ""))
    return termos


def montar_consulta_fts(texto: str, modo="e") -> str:
    """Traduz termos, frases e prefixos em uma expressão FTS5 literal."""
    if modo not in ("e", "ou"):
        raise ValueError("O modo de busca deve ser 'e' ou 'ou'.")
    return (" AND " if modo == "e" else " OR ").join(_termos_fts(texto))


def _sem_acentos(texto: str) -> str:
    texto = texto.casefold()
    if texto.isascii():
        return texto
    return "".join(
        caractere for caractere in unicodedata.normalize("NFD", texto)
        if not unicodedata.combining(caractere)
    )


def _slug(texto: str) -> str:
    return "-".join(re.findall(_PALAVRA, _sem_acentos(texto)))


def _cascata(consulta, termos):
    # A frase livre mantém as preposições. Aspas e prefixos explícitos
    # conservam o significado original nas expressões seguintes.
    palavras = re.findall(_PALAVRA, unicodedata.normalize("NFC", consulta))
    frase = '"' + " ".join(palavras) + '"'
    if '"' not in consulta and "*" not in consulta:
        yield frase, 0
    if len(termos) > 1:
        yield f"NEAR({' '.join(termos)}, {_DISTANCIA_NEAR})", 1
    yield " AND ".join(termos), 0 if len(termos) == 1 else 2
    if len(termos) > 1:
        yield " OR ".join(termos), 3


def _tokens(texto):
    return re.findall(_PALAVRA, _sem_acentos(texto or ""))


def _termo_literal(termo):
    return _tokens(termo), termo.endswith("*")


def _ocorrencias(tokens, termo):
    palavras, prefixo = termo
    largura = len(palavras)
    for inicio in range(len(tokens) - largura + 1):
        trecho = tokens[inicio:inicio + largura]
        if trecho == palavras or (prefixo and trecho[-1].startswith(palavras[-1])
                                  and trecho[:-1] == palavras[:-1]):
            yield inicio, inicio + largura


def _relevancia_texto(tokens, frase, termos):
    if not tokens:
        return 0
    if frase and next(_ocorrencias(tokens, frase), None) is not None:
        return _PESOS_CASCATA[0]
    ocorrencias = [list(_ocorrencias(tokens, termo)) for termo in termos]
    if len(termos) == 1:
        return _PESOS_CASCATA[0] if ocorrencias[0] else 0
    if all(ocorrencias):
        for primeiro in ocorrencias:
            for inicio, fim in primeiro:
                if all(any(inicio <= i and f <= fim + _DISTANCIA_NEAR + len(palavras)
                           for i, f in lista)
                       for lista, (palavras, _) in zip(ocorrencias, termos)):
                    return _PESOS_CASCATA[1]
        return _PESOS_CASCATA[2]
    proporcao = sum(bool(lista) for lista in ocorrencias) / len(termos)
    return _PESOS_CASCATA[3] * proporcao


_PROXIMO_DISPOSITIVO = f"""
    SELECT {_CAMPOS_NORMA}, d.id AS dispositivo_id, d.rotulo, d.artigo,
           d.titulo_secao, d.ordem, d.texto AS texto_artigo
    FROM dispositivos d JOIN normas n ON n.id = d.norma_id
    WHERE d.id = (
        SELECT id FROM dispositivos WHERE norma_id = ? AND ordem > ?
        ORDER BY ordem LIMIT 1
    )
"""


def _pontuar(relevancia, bm25, linha, relevancia_texto):
    metadados = max(relevancia_texto(linha[campo])
                    for campo in ("titulo", "ementa"))
    return relevancia * (1 + _AJUSTE_BM25 * bm25 / (1 + bm25)) * (1 + _BONUS_NORMA * metadados)


def _relevancia_artigo(linha, tier, relevancia_texto):
    relevancia = _PESOS_CASCATA[tier]
    texto = linha["texto_artigo"]
    corpo = _CABECALHO_MD.sub("", texto)
    # O indexador antigo anexava cabeçalhos de abertura ao artigo anterior.
    if corpo != texto or tier == len(_PESOS_CASCATA) - 1:
        relevancia = min(relevancia, relevancia_texto(corpo))
    secao = relevancia_texto(linha["titulo_secao"])
    if secao == _PESOS_CASCATA[0]:
        return _PESO_SECAO
    if relevancia:
        # Consultas que misturam o nome da norma e o assunto do artigo podem
        # dividir seus termos entre o dispositivo e os metadados da norma.
        # Só elevar quando essa união cobre mais termos do que o dispositivo.
        termos = getattr(relevancia_texto, "termos", ())
        if len(termos) >= 2:
            corpo_tokens = _tokens(corpo + " " + (linha["titulo_secao"] or ""))
            metadados_tokens = _tokens((linha["titulo"] or "") + " " + (linha["ementa"] or ""))
            cobertura_corpo = sum(bool(list(_ocorrencias(corpo_tokens, termo))) for termo in termos)
            cobertura_unida = sum(
                bool(list(_ocorrencias(corpo_tokens, termo)))
                or bool(list(_ocorrencias(metadados_tokens, termo)))
                for termo in termos
            )
            cobertura_metadados = sum(
                bool(list(_ocorrencias(metadados_tokens, termo))) for termo in termos
            )
            if cobertura_unida > cobertura_corpo and cobertura_metadados:
                cobertura = (_PESOS_CASCATA[1] if cobertura_unida == len(termos)
                             else _PESOS_CASCATA[3] * cobertura_unida / len(termos))
                relevancia = max(relevancia, cobertura + _BONUS_NORMA * cobertura_metadados / len(termos))
        return relevancia + _BONUS_NORMA * secao
    return 0


def buscar(
    con, consulta, *, esfera=None, uf=None, municipio=None, tipo=None, ano_de=None,
    ano_ate=None, vigentes=False, nivel="dispositivo", limite=20,
) -> list[dict]:
    """Combina frase, proximidade, conjunção e disjunção por relevância."""
    return _buscar_cascata(
        con, consulta, esfera=esfera, uf=uf, municipio=municipio, tipo=tipo,
        ano_de=ano_de, ano_ate=ano_ate, vigentes=vigentes, nivel=nivel, limite=limite,
    )


def _buscar_cascata(
    con, consulta, *, esfera=None, uf=None, municipio=None, tipo=None, ano_de=None,
    ano_ate=None, vigentes=False, nivel="dispositivo", limite=20, trechos=True,
    excluir_municipio=None,
):
    if nivel not in _BUSCA_POR_NIVEL:
        raise ValueError("O nível deve ser 'dispositivo' ou 'norma'.")
    if limite < 0:
        raise ValueError(_MENSAGEM_LIMITE)

    termos = _termos_fts(consulta)
    if not termos or limite == 0:
        return []

    sql = _BUSCA_POR_NIVEL[nivel]
    valores = []
    for filtro, valor in (
        ("n.esfera = ?", esfera.casefold() if esfera is not None else None),
        ("n.uf = ?", uf.upper() if uf is not None else None),
        ("n.municipio_slug = ?", _slug(municipio) if municipio is not None else None),
        ("n.municipio_slug IS NOT ?", excluir_municipio),
        ("n.tipo_slug = ?", _slug(tipo) if tipo is not None else None),
        ("n.ano >= ?", ano_de),
        ("n.ano <= ?", ano_ate),
    ):
        if valor is not None:
            sql += " AND " + filtro
            valores.append(valor)
    if vigentes:
        sql += " AND n.revogada IS NOT 1"
    sql += " ORDER BY pontuacao DESC, (n.municipio_slug IS ?) DESC, n.id"
    if nivel == "dispositivo":
        sql += ", d.ordem"
    sql += " LIMIT ?"

    filtros = (*valores, config.MUNICIPIO_FOCO, max(_MINIMO_CANDIDATOS, limite * _FATOR_CANDIDATOS))
    literais = [_termo_literal(termo) for termo in termos]
    etapas = list(dict(_cascata(consulta, termos)).items())
    frase = _termo_literal(etapas[0][0]) if etapas[0][1] == 0 else None

    def relevancia_texto(texto):
        return _relevancia_texto(_tokens(texto), frase, literais)

    relevancia_texto.termos = literais

    chave = "dispositivo_id" if nivel == "dispositivo" else "norma_id"
    resultados = {}
    proximos = {}
    for expressao, tier in etapas:
        for registro in con.execute(sql, (trechos, *_TRECHO, expressao, *filtros)):
            linha = dict(registro)
            relevancia = (_relevancia_artigo(linha, tier, relevancia_texto)
                          if nivel == "dispositivo" else _PESOS_CASCATA[tier])
            pontos = _pontuar(relevancia, linha["pontuacao"], linha, relevancia_texto) if relevancia else 0
            anterior = resultados.get(linha[chave])
            if pontos and (anterior is None or pontos > anterior["pontuacao"]):
                resultados[linha[chave]] = {**linha, "pontuacao": pontos}
            if nivel == "dispositivo" and tier == 0 and linha[chave] not in proximos:
                if any(relevancia_texto(titulo) == _PESOS_CASCATA[0]
                       for titulo in _CABECALHO_MD.findall(linha["texto_artigo"])):
                    proximos[linha[chave]] = (linha["norma_id"], linha["ordem"], linha["pontuacao"])
    for norma_id, ordem, bm25 in proximos.values():
        registro = con.execute(_PROXIMO_DISPOSITIVO, (norma_id, ordem)).fetchone()
        if registro is None:
            continue
        linha = dict(registro)
        secao = linha["titulo_secao"]
        if relevancia_texto(secao) == _PESOS_CASCATA[0]:
            pontos = _pontuar(_PESO_SECAO, bm25, linha, relevancia_texto)
            anterior = resultados.get(linha[chave])
            if anterior is None or pontos > anterior["pontuacao"]:
                resultados[linha[chave]] = {**linha, "pontuacao": pontos, "trecho": f"[[{secao}]]"}

    ordenados = sorted(resultados.values(), key=lambda r: (
        -r["pontuacao"], r["municipio_slug"] != config.MUNICIPIO_FOCO,
        -r["peso"], r["norma_id"], r.get("ordem", 0),
    ))
    return [{k: v for k, v in linha.items() if k not in ("texto_artigo", "peso", "ordem")}
            for linha in ordenados[:limite]]


def contexto(con, dispositivo_id, vizinhos=1) -> list[dict]:
    """Retorna o dispositivo e os registros mais próximos de cada lado."""
    if vizinhos < 0:
        raise ValueError("A quantidade de vizinhos deve ser maior ou igual a zero.")
    linhas = con.execute(
        """
        WITH alvo AS (
            SELECT * FROM dispositivos WHERE id = ?
        ), anteriores AS (
            SELECT d.* FROM dispositivos d JOIN alvo a ON d.norma_id = a.norma_id
            WHERE d.ordem < a.ordem ORDER BY d.ordem DESC LIMIT ?
        ), posteriores AS (
            SELECT d.* FROM dispositivos d JOIN alvo a ON d.norma_id = a.norma_id
            WHERE d.ordem > a.ordem ORDER BY d.ordem LIMIT ?
        )
        SELECT * FROM anteriores
        UNION ALL SELECT * FROM alvo
        UNION ALL SELECT * FROM posteriores
        ORDER BY ordem
        """,
        (dispositivo_id, vizinhos, vizinhos),
    )
    return [dict(linha) for linha in linhas]


def obter_norma(con, ref) -> dict | None:
    """Localiza uma norma por ID, tipo, número/ano ou referência nominal."""
    referencia = " ".join(_sem_acentos(str(ref)).split())
    referencia = _REF_ARTIGO.sub("", referencia)
    if re.fullmatch(r"[0-9]+", referencia):
        linha = con.execute("SELECT * FROM normas WHERE id = ?", (referencia,)).fetchone()
        return dict(linha) if linha is not None else None

    sql = "SELECT * FROM normas WHERE tipo_slug = ?"
    if _REF_CF.fullmatch(referencia):
        sql += " AND esfera = ?"
        valores = ["constituicao", "federal"]
    elif organica := _REF_ORGANICA.fullmatch(referencia):
        sql += " AND esfera = ? AND municipio_slug = ?"
        municipio = organica["municipio"]
        valores = ["lei-organica", "municipal", _slug(municipio) if municipio else config.MUNICIPIO_FOCO]
    elif numerada := _REF_NUMERADA.fullmatch(referencia):
        sql += " AND ano = ? AND replace(numero, '.', '') = ?"
        valores = [_REF_TIPOS[numerada["tipo"]], int(numerada["ano"]), numerada["numero"].replace(".", "")]
        esfera, municipio = numerada["esfera"], numerada["municipio"]
        if municipio:
            if esfera not in (None, "municipal"):
                return None
            sql += " AND municipio_slug = ?"
            valores.append(_slug(municipio))
            esfera = "municipal"
        if esfera:
            sql += " AND esfera = ?"
            valores.append(esfera)
    else:
        return None

    sql += """
        ORDER BY (esfera = 'federal') DESC, (municipio_slug IS ?) DESC, peso DESC, id
        LIMIT 1
    """
    linha = con.execute(sql, (*valores, config.MUNICIPIO_FOCO)).fetchone()
    return dict(linha) if linha is not None else None


def artigo(con, norma_id, artigo: str) -> dict | None:
    """Localiza um artigo pela numeração normalizada do índice."""
    numero = _NUMERO_ARTIGO.fullmatch(str(artigo).strip())
    if not numero:
        return None
    base, sufixo = numero.groups()
    base = base.lstrip("0") or "0"
    identificador = f"{base}-{sufixo.upper()}" if sufixo else base
    linha = con.execute(
        "SELECT * FROM dispositivos WHERE norma_id = ? AND artigo = ? ORDER BY ordem LIMIT 1",
        (norma_id, identificador),
    ).fetchone()
    return dict(linha) if linha is not None else None


def _configurar_terminal() -> None:
    for fluxo in (sys.stdout, sys.stderr):
        if hasattr(fluxo, "reconfigure"):
            fluxo.reconfigure(encoding="utf-8")


def _imprimir_json(dados) -> None:
    print(json.dumps(dados, ensure_ascii=False, indent=2))


def _erro_cli(mensagem: str) -> int:
    print(mensagem, file=sys.stderr)
    return 1


def main(argv: list[str]) -> int:
    _configurar_terminal()
    parser = argparse.ArgumentParser(prog="leis buscar", description="Busca no índice de legislação.")
    parser.add_argument("consulta", metavar="TERMOS")
    parser.add_argument("--esfera", choices=_ESFERAS)
    parser.add_argument("--municipio")
    parser.add_argument("--tipo")
    parser.add_argument("--de", dest="ano_de", type=int, metavar="ANO")
    parser.add_argument("--ate", dest="ano_ate", type=int, metavar="ANO")
    parser.add_argument("--vigentes", action="store_true")
    parser.add_argument("--normas", action="store_true")
    parser.add_argument("--limite", type=int, default=20)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.limite < 0:
        parser.error(_MENSAGEM_LIMITE)

    try:
        with closing(conectar()) as con:
            resultados = buscar(
                con, args.consulta, esfera=args.esfera, municipio=args.municipio, tipo=args.tipo,
                ano_de=args.ano_de, ano_ate=args.ano_ate, vigentes=args.vigentes,
                nivel="norma" if args.normas else "dispositivo", limite=args.limite,
            )
    except sqlite3.Error:
        return _erro_cli(_MENSAGEM_BANCO)

    if args.json:
        _imprimir_json(resultados)
    elif not resultados:
        print(_MENSAGEM_SEM_RESULTADOS)
    else:
        for resultado in resultados:
            partes = [resultado["titulo"], resultado["esfera"], resultado["municipio"], resultado.get("rotulo")]
            print(" | ".join(parte for parte in partes if parte))
            print(resultado["trecho"])
            print(f'Fonte: {resultado["fonte"] or "indisponível"}\n')
    return 0


def main_norma(argv: list[str]) -> int:
    _configurar_terminal()
    parser = argparse.ArgumentParser(prog="leis norma", description="Mostra uma norma ou um artigo.")
    parser.add_argument("ref", metavar="REF")
    parser.add_argument("--artigo", metavar="N")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    referencia_artigo = _REF_ARTIGO.search(args.ref.strip())
    numero = args.artigo
    if numero is None and referencia_artigo:
        numero = referencia_artigo["artigo"]
    try:
        with closing(conectar()) as con:
            norma = obter_norma(con, args.ref)
            if norma is None:
                return _erro_cli(_MENSAGEM_NORMA_AUSENTE)
            dados = norma
            if numero is not None:
                dispositivo = artigo(con, norma["id"], numero)
                if dispositivo is None:
                    return _erro_cli(_MENSAGEM_ARTIGO_AUSENTE)
                dados = {**dispositivo, "titulo": norma["titulo"], "fonte": norma["fonte"]}
    except sqlite3.Error:
        return _erro_cli(_MENSAGEM_BANCO)

    if args.json:
        _imprimir_json(dados)
    else:
        if norma["titulo"]:
            print(norma["titulo"])
        print(dados["texto"])
        print(f'Fonte: {norma["fonte"] or "indisponível"}')
    return 0
