"""Importa documentos locais de Barra do Choça para a base Markdown."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import date
from hashlib import sha256
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile
from zipfile import BadZipFile

from docx import Document
from docx.opc.exceptions import PackageNotFoundError
from pypdf import PdfReader
from pypdf.errors import PyPdfError

from . import config


CODIGO_IBGE = 2902906
FORMATOS = {".pdf": "PDF", ".html": "HTML", ".htm": "HTML", ".docx": "DOCX", ".txt": "TXT"}
LEIA_ME = "leia-me.txt"
TIPOS = (
    (r"emenda\s+[àa]\s+lei\s+org[âa]nica", "Emenda à Lei Orgânica", "emendas-lei-organica"),
    (r"decreto\s+legislativo", "Decreto Legislativo", "decretos-legislativos"),
    (r"lei\s+complementar(?:\s+municipal)?", "Lei Complementar", "leis-complementares"),
    (r"lei\s+org[âa]nica", "Lei Orgânica", "lei-organica"),
    (r"decreto(?:\s+municipal)?", "Decreto", "decretos"),
    (r"resolu[çc][ãa]o", "Resolução", "resolucoes"),
    (r"portaria", "Portaria", "portarias"),
    (r"lei(?:\s+(?:municipal|ordin[áa]ria))?", "Lei Ordinária", "leis-ordinarias"),
)
MARCADOR_NUMERO = r"n(?:\s*[.°ºo])*"
NUMERO_PENDENTE = re.compile(rf"\s+{MARCADOR_NUMERO}$", re.IGNORECASE)
LIMITE_LINHAS_DATA = 3
EPIGRAFE = re.compile(
    r"^(?P<tipo>" + "|".join(f"(?P<t{i}>{padrao})" for i, (padrao, _, _) in enumerate(TIPOS))
    + r")(?=\s|$)"
    + rf"(?:\s+(?:{MARCADOR_NUMERO}\s*)?(?P<numero>[0-9]+(?:\.[0-9]{{3}})*)(?![\d.])"
    + r"(?:\s*/\s*(?P<ano>[0-9]{4})\b)?)?",
    re.IGNORECASE,
)
MESES = {nome: i for i, nome in enumerate(
    "janeiro fevereiro março abril maio junho julho agosto setembro outubro novembro dezembro".split(), 1
)}
DATA = re.compile(
    r"\b(?P<dia>[0-9]{1,2})(?:[º°])?"
    r"(?:\s*/\s*(?P<mes_num>[0-9]{1,2})\s*/\s*"
    r"|\s+de\s+(?P<mes_nome>" + "|".join((*MESES, "marco")) + r")\s+de\s+)"
    r"(?P<ano>[0-9]{4})\b", re.IGNORECASE,
)
ARTIGO = re.compile(
    r"^(?P<recuo>[ \t]*)(?:\*\*)?art\.?[ \t]*(?P<numero>[0-9]+)"
    r"(?:[ \t]*\.?[º°o])?(?P<sufixo>[-–][a-z](?=[\s.:;–—*]|$))?"
    r"(?:\.)?(?:\*\*)?(?=[\s:;–—-]|$)", re.IGNORECASE | re.MULTILINE,
)
PREAMBULO = re.compile(
    r"^(?:(?:o|a)\s+(?:prefeit[oa]|c[âa]mara|mesa|presidente|vereadores)\b"
    r"|(?:fa[çc]o|faz)\s+saber\b|(?:decreta|resolve|promulga|sanciona)\b"
    r"|(?:considerando|no uso de suas atribui[çc][õo]es)\b)", re.IGNORECASE,
)
SECAO = re.compile(
    r"^(?:cap[íi]tulo|t[íi]tulo|se[çc][ãa]o|subse[çc][ãa]o|livro|parte)"
    r"\s+(?:[ivxlcdm]+|\d+|[úu]nic[oa])\b", re.IGNORECASE,
)
SEM_TIPO, SEM_ANO, SEM_NUMERO = "sem-tipo", "sem-ano", "sem-numero"


class _TextoHTML(HTMLParser):
    BLOCOS = {
        "article", "aside", "blockquote", "br", "div", "footer", "h1", "h2", "h3",
        "h4", "h5", "h6", "header", "hr", "li", "main", "p", "section", "td", "th", "tr",
    }
    OCULTOS = {"head", "nav", "script", "style", "template"}

    def __init__(self):
        super().__init__()
        self.partes = []
        self.ocultos = []

    def handle_starttag(self, tag, attrs):
        if tag in self.OCULTOS:
            self.ocultos.append(tag)
        if not self.ocultos and tag in self.BLOCOS:
            self.partes.append("\n\n")

    def handle_endtag(self, tag):
        if self.ocultos and tag == self.ocultos[-1]:
            self.ocultos.pop()
        if not self.ocultos and tag in self.BLOCOS and tag != "br":
            self.partes.append("\n\n")

    def handle_data(self, data):
        if not self.ocultos:
            self.partes.append(re.sub(r"\s+", " ", data))


def extrair_texto(caminho: Path) -> str:
    """Extrai texto de um arquivo local conforme sua extensão."""
    formato = FORMATOS[caminho.suffix.lower()]
    if formato == "PDF":
        with caminho.open("rb") as arquivo:
            return "\n\n".join(pagina.extract_text() for pagina in PdfReader(arquivo).pages)
    if formato == "DOCX":
        return "\n\n".join(paragrafo.text for paragrafo in Document(caminho).paragraphs)
    texto = caminho.read_text(encoding="utf-8-sig")
    if formato == "HTML":
        parser = _TextoHTML()
        parser.feed(texto)
        parser.close()
        return "".join(parser.partes)
    return texto


def _data_epigrafe(trecho: str) -> tuple[str | None, str | None]:
    # A data pode seguir o número com vírgula, traço ou a preposição «de».
    encontrado = DATA.match(re.sub(r"^[\s,–—-]*(?:de\s+)?", "", trecho, flags=re.IGNORECASE))
    if not encontrado:
        return None, None
    ano = encontrado["ano"]
    nome_mes = (encontrado["mes_nome"] or "").lower().replace("marco", "março")
    mes = int(encontrado["mes_num"]) if encontrado["mes_num"] else MESES[nome_mes]
    try:
        return date(int(ano), mes, int(encontrado["dia"])).isoformat(), ano
    except ValueError:
        return None, None


def _ementa(linhas: list[str]) -> str | None:
    partes = []
    no_preambulo = False
    for linha in linhas:
        if ARTIGO.match(linha) or SECAO.match(linha):
            break
        if not linha:
            if partes:
                break
            no_preambulo = False
            continue
        if no_preambulo or PREAMBULO.match(linha):
            if partes:
                break
            no_preambulo = not linha.endswith((".", ":", ";", "!", "?"))
            continue
        partes.append(linha)
    return " ".join(partes) or None


def detectar_metadados(texto: str) -> dict[str, str | None]:
    """Lê tipo, título, número, data, ano e ementa a partir da epígrafe."""
    linhas = [" ".join(linha.split()) for linha in texto.splitlines()]
    for i, linha in enumerate(linhas):
        epigrafe = EPIGRAFE.match(linha)
        if not epigrafe:
            continue
        seguinte = i + 1
        resto = linha[epigrafe.end():]
        if NUMERO_PENDENTE.fullmatch(resto) and seguinte < len(linhas):
            candidata = f"{linha} {linhas[seguinte]}"
            epigrafe_dividida = EPIGRAFE.match(candidata)
            if epigrafe_dividida["numero"]:
                epigrafe, linha = epigrafe_dividida, candidata
                seguinte += 1
                resto = linha[epigrafe.end():]
        # Evita confundir uma frase iniciada por «lei» com o título de uma norma.
        if not epigrafe["numero"] and resto and not NUMERO_PENDENTE.fullmatch(resto) and not re.match(
            r"^\s+(?:d[ao]\s+munic[íi]pio\b|de\s+\d)", resto, re.IGNORECASE,
        ):
            continue
        tipo, slug = next(
            (tipo, slug) for j, (_, tipo, slug) in enumerate(TIPOS) if epigrafe[f"t{j}"]
        )
        data, ano_data = _data_epigrafe(resto)
        if not data:
            continuacao = []
            for parte in linhas[seguinte:seguinte + LIMITE_LINHAS_DATA]:
                if not parte:
                    break
                continuacao.append(parte)
                complemento = " ".join(continuacao)
                data, ano_data = _data_epigrafe(f"{resto} {complemento}")
                if data:
                    linha = f"{linha} {complemento}"
                    seguinte += len(continuacao)
                    break
        ano_numero = epigrafe["ano"]
        if ano_numero and ano_data and ano_numero != ano_data:
            data, ano_data, ano_numero = None, None, None
        return {
            "titulo": linha, "tipo": tipo, "tipo_slug": slug,
            "numero": epigrafe["numero"].replace(".", "") if epigrafe["numero"] else None,
            "data": data, "ano": ano_numero or ano_data, "ementa": _ementa(linhas[seguinte:]),
        }
    return dict.fromkeys(("titulo", "tipo", "tipo_slug", "numero", "data", "ano", "ementa"))


def normalizar_artigos(texto: str) -> str:
    """Padroniza os rótulos no início das linhas seguindo a numeração da base."""
    def rotulo(encontrado):
        numero = encontrado["numero"]
        ordinal = "º" if int(numero) < 10 else ""
        sufixo = (encontrado["sufixo"] or "").upper().replace("–", "-")
        return f'{encontrado["recuo"]}**Art. {numero}{ordinal}{sufixo}**'

    return ARTIGO.sub(rotulo, texto)


def _markdown(cabecalho: dict, corpo: str) -> str:
    linhas = ["---"]
    for chave, valor in cabecalho.items():
        if valor is None:
            literal = "null"
        elif isinstance(valor, (int, date)):
            literal = str(valor)
        else:
            literal = json.dumps(valor, ensure_ascii=False)
        linhas.append(f"{chave}: {literal}")
    return "\n".join([*linhas, "---", "", corpo, ""])


def _preparar(caminho: Path, formato: str, texto: str, fonte_url: str | None):
    dados = detectar_metadados(texto)
    corpo = normalizar_artigos(texto)
    tipo = dados["tipo_slug"] or SEM_TIPO
    ano = dados["ano"] or SEM_ANO
    numero = dados["numero"] or SEM_NUMERO
    nome = f"{tipo}-{numero}-{ano}"
    if not all(dados[campo] for campo in ("tipo_slug", "numero", "ano")):
        # Uma chave incompleta não identifica a norma e pode coincidir com outras.
        nome += "-" + sha256(corpo.encode("utf-8")).hexdigest()[:12]
    relativo = Path("municipais", config.UF_FOCO, config.MUNICIPIO_FOCO, tipo, ano, f"{nome}.md")
    cabecalho = {
        "titulo": dados["titulo"],
        "tipo": dados["tipo"],
        "numero": dados["numero"],
        "data": date.fromisoformat(dados["data"]) if dados["data"] else None,
        "ementa": dados["ementa"],
        "municipio": config.MUNICIPIO_FOCO_NOME,
        "uf": config.UF_FOCO,
        "codigo_ibge": CODIGO_IBGE,
        "fonte": fonte_url or f"arquivo local: {caminho.name}",
        "baixado_em": date.today(),
        "revogada": None,
        "versao_texto": f"importado de {formato}",
    }
    ausentes = [campo for campo in ("titulo", "tipo", "numero", "data", "ano", "ementa")
                if dados[campo] is None]
    return relativo, _markdown(cabecalho, corpo), ausentes


def _gravar(destino: Path, conteudo: str, dry_run: bool) -> str:
    try:
        anterior = destino.read_text(encoding="utf-8")
    except FileNotFoundError:
        anterior = None
    if anterior is not None:
        # A data da importação anterior permanece quando o documento é idêntico.
        sem_data = re.compile(r"(?m)^baixado_em: \d{4}-\d{2}-\d{2}$")
        if sem_data.sub("", anterior, count=1) == sem_data.sub("", conteudo, count=1):
            return "inalterado"
    if dry_run:
        return "seria atualizado" if anterior is not None else "seria gravado"
    destino.parent.mkdir(parents=True, exist_ok=True)
    temporario = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                dir=destino.parent, delete=False) as arquivo:
            temporario = Path(arquivo.name)
            arquivo.write(conteudo)
        temporario.replace(destino)
    finally:
        if temporario is not None:
            temporario.unlink(missing_ok=True)
    return "atualizado" if anterior is not None else "gravado"


def _entradas(caminhos: list[Path]):
    vistos = set()
    for caminho in caminhos:
        candidatos = sorted(caminho.rglob("*")) if caminho.is_dir() else [caminho]
        for candidato in candidatos:
            if candidato.name.lower() == LEIA_ME:
                continue
            if caminho != candidato and (
                not candidato.is_file() or candidato.suffix.lower() not in FORMATOS
                or any(p.startswith("_") for p in candidato.relative_to(caminho).parts[:-1])
            ):
                continue
            chave = candidato.resolve()
            if chave not in vistos:
                vistos.add(chave)
                yield candidato


def main(argv: list[str] | None = None) -> int:
    """Importa os arquivos selecionados e imprime o relatório do lote."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="python -m leis importar", description=__doc__)
    parser.add_argument("entradas", nargs="*", type=Path, metavar="ARQUIVO_OU_PASTA")
    parser.add_argument("--fonte-url", metavar="URL", help="URL de origem dos documentos")
    parser.add_argument("--dry-run", action="store_true", help="Simula a importação")
    parser.add_argument("--saida", type=Path, default=config.EXTRA, metavar="DIR",
                        help="Raiz de saída dos arquivos Markdown")
    args = parser.parse_args(argv)
    contagem = Counter()
    pendencias = []
    for caminho in _entradas(args.entradas or [config.ENTRADA_MUNICIPAL]):
        formato = FORMATOS.get(caminho.suffix.lower())
        if formato is None:
            pendencias.append(f"{caminho.name}: caminho inexistente ou formato não suportado")
            contagem["erros"] += 1
            continue
        try:
            texto = extrair_texto(caminho).strip()
            if not texto:
                motivo = "precisa de OCR" if formato == "PDF" else "arquivo sem texto"
                pendencias.append(f"{caminho.name}: {motivo}")
                contagem[motivo] += 1
                continue
            relativo, conteudo, ausentes = _preparar(caminho, formato, texto, args.fonte_url)
            estado = _gravar(args.saida / relativo, conteudo, args.dry_run)
        except (OSError, ValueError, PyPdfError, PackageNotFoundError, BadZipFile, SyntaxError):
            pendencias.append(f"{caminho.name}: não foi possível ler o arquivo ou gravar a saída")
            contagem["erros"] += 1
            continue
        contagem[estado] += 1
        print(f"{caminho.name}: {estado} → {relativo.as_posix()}")
        if ausentes:
            pendencias.append(f"{caminho.name}: campos não detectados: {', '.join(ausentes)}")
    resumo = ", ".join(f"{estado}: {quantidade}" for estado, quantidade in sorted(contagem.items()))
    print(f"\nResumo: {resumo or 'nenhum documento para importar'}")
    for pendencia in pendencias:
        print(pendencia)
    return int(contagem["erros"] > 0)
