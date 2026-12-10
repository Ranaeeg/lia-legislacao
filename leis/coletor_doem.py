"""Coleta normas de Barra do Choça publicadas no Diário Oficial (DOEM)."""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
from html.parser import HTMLParser
import json
import math
import os
from pathlib import Path
import re
import ssl
import subprocess
import sys
from tempfile import NamedTemporaryFile
import time
from unicodedata import combining, normalize
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from pypdf import PdfReader
from pypdf.errors import PyPdfError

from . import config
from .processos import SEM_JANELA
from .importar_municipal import (
    ARTIGO, CODIGO_IBGE, DATA, EPIGRAFE, MESES, SEM_ANO, SEM_NUMERO, TIPOS,
    _markdown, detectar_metadados, extrair_texto, normalizar_artigos,
)
from .ocr import OcrIndisponivel, ocr_pdf, precisa_ocr


HOST = "doem.org.br"
BASE = f"https://{HOST}/ba/barradochoca"
PESQUISA = f"{BASE}/pesquisar"
USER_AGENT = "ColetorLegislacaoBarraDoChoca/1.0 (pesquisa legislativa; uso nao comercial)"
INICIO, FIM = date(2018, 1, 1), date(2023, 3, 31)
INTERVALO, TIMEOUT, TENTATIVAS, MAX_REDIRECIONAMENTOS = 2.0, 30, 3, 5
REDIRECIONAMENTOS = {301, 302, 303, 307, 308}
CADERNOS_PADRAO = ("lei", "lei-complementar", "lei-organica", "emenda")
SEM_TEXTO = "PDF sem corpo de ato pesquisável; precisa de OCR"
NAO_LOCALIZADO = "ato não localizado no texto do PDF"
VERSAO_TEXTO = "extraído do Diário Oficial (DOEM) por pypdf"
VERSAO_OCR = "extraído do Diário Oficial (DOEM) por OCR (Windows.Media.Ocr) — conferir com o original"


@dataclass(frozen=True)
class Edicao:
    numero: int
    ano: int
    data: str
    codigo: str
    url_previsualizar: str
    atos: list[dict[str, str]]


@dataclass(frozen=True)
class Ato:
    caderno: str
    titulo: str
    texto: str
    pagina_inicial: int
    pagina_final: int
    numeros_faltantes: tuple[int, ...] = ()


def _url_doem(url: str) -> str:
    partes = urlsplit(url)
    if (partes.scheme not in ("http", "https") or partes.netloc.lower() != HOST
            or re.search(r"[\\\x00-\x20\x7f]", url)):
        raise ValueError(f"URL fora de {HOST}: {url}")
    return url


def _data_diario(texto: str) -> str:
    trecho = DATA.fullmatch(texto)
    if not trecho:
        raise ValueError(f"Data da edição inválida: {texto}")
    mes = int(trecho["mes_num"]) if trecho["mes_num"] else MESES[
        trecho["mes_nome"].lower().replace("marco", "março")
    ]
    return date(int(trecho["ano"]), mes, int(trecho["dia"])).isoformat()


class _BuscaHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.edicoes = []
        self.cadernos = {}
        self.divs = 0
        self.no_catalogo = False
        self.capturas = []
        self.caderno = ""
        self.cabecalho = ""
        self.data = ""
        self.url = ""
        self.atos = []

    def handle_starttag(self, tag, attrs):
        atributos = dict(attrs)
        classes = (atributos.get("class") or "").split()
        if tag == "select":
            self.no_catalogo = atributos.get("name") == "cadernos_id[]"
        if tag == "option" and self.no_catalogo and (atributos.get("value") or "").isdigit():
            self.capturas.append((tag, "opcao", int(atributos["value"]), []))
        if tag == "div" and (self.divs or "box-diario" in classes):
            self.divs += 1
        if not self.divs:
            return
        if tag == "h2":
            self.capturas.append((tag, "cabecalho", None, []))
        if "data-diario" in classes:
            self.capturas.append((tag, "data", None, []))
        if tag == "a":
            href = atributos.get("href") or ""
            if "caderno-link" in classes:
                self.capturas.append((tag, "caderno", None, []))
            elif "/diarios/previsualizar/" in urlsplit(href).path:
                self.url = _url_doem(urljoin(BASE + "/", href))
                if self.caderno:
                    self.capturas.append((tag, "ato", None, []))

    def handle_data(self, data):
        for _, _, _, partes in self.capturas:
            partes.append(data)

    def handle_endtag(self, tag):
        if self.capturas and self.capturas[-1][0] == tag:
            _, campo, valor, partes = self.capturas.pop()
            texto = " ".join("".join(partes).split())
            if campo == "opcao":
                self.cadernos[re.sub(r"\s+\(\d+\)$", "", texto)] = valor
            elif campo == "ato":
                self.atos.append({"caderno": self.caderno, "titulo": texto})
            else:
                setattr(self, campo, texto)
        if tag == "select":
            self.no_catalogo = False
        if not self.divs:
            return
        if tag == "ul":
            self.caderno = ""
        if tag == "div":
            self.divs -= 1
            if not self.divs:
                self._fechar_edicao()

    def _fechar_edicao(self):
        epigrafe = re.match(r"Edição\s+([\d.]+)\s*\|\s*Ano\s+(\d+)", self.cabecalho)
        if not epigrafe or not self.url or not self.data:
            raise ValueError("Edição DOEM sem número, data ou link de visualização")
        codigo = urlsplit(self.url).path.rstrip("/").rsplit("/", 1)[-1]
        self.edicoes.append(Edicao(
            int(epigrafe[1].replace(".", "")), int(epigrafe[2]), _data_diario(self.data),
            codigo, self.url, self.atos,
        ))
        self.caderno = self.cabecalho = self.data = self.url = ""
        self.atos = []


def parse_busca(html: str) -> list[Edicao]:
    """Lê as edições e os títulos listados na página de busca."""
    parser = _BuscaHTML()
    parser.feed(html)
    parser.close()
    return parser.edicoes


def parse_cadernos(html: str) -> dict[str, int]:
    """Lê nomes e IDs do filtro de cadernos, sem as contagens da busca."""
    parser = _BuscaHTML()
    parser.feed(html)
    parser.close()
    return parser.cadernos


class _VisualizadorHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.pdf = None

    def handle_starttag(self, tag, attrs):
        atributo = {"iframe": "src", "embed": "src", "object": "data"}.get(tag)
        src = dict(attrs).get(atributo) or ""
        partes = urlsplit(src)
        if self.pdf is None and partes.path.endswith("/pdf.js/web/viewer.html"):
            visualizador = _url_doem(urljoin(BASE + "/", src))
            arquivos = parse_qs(urlsplit(visualizador).query).get("file", [])
            if arquivos:
                self.pdf = _url_doem(urljoin(visualizador, arquivos[0]))


def extrair_url_pdf(html_previsualizar: str) -> str:
    """Resolve o parâmetro file do visualizador PDF.js."""
    parser = _VisualizadorHTML()
    parser.feed(html_previsualizar)
    parser.close()
    if parser.pdf is None:
        raise ValueError("Visualizador DOEM sem URL de PDF")
    return parser.pdf


def _comparavel(texto: str) -> str:
    return "".join(c for c in normalize("NFKD", texto.lower()) if not combining(c))


def _linha(texto: str) -> str:
    return " ".join(_comparavel(texto).split())


TIPO_CADERNO = {
    "lei": "leis-ordinarias", "lei ordinaria": "leis-ordinarias",
    "lei complementar": "leis-complementares", "lei organica": "lei-organica",
    "emenda": "emendas-lei-organica", "emenda a lei organica": "emendas-lei-organica",
    "decreto": "decretos", "decreto legislativo": "decretos-legislativos",
    "resolucao": "resolucoes", "portaria": "portarias",
}
REVISAO = re.compile(r"\b(republica(?:[cç][aã]o|d[ao])|retifica(?:[cç][aã]o|d[ao])|errata)\b",
                     re.IGNORECASE)
PREFIXO_REVISAO = re.compile(rf"^(?:{REVISAO.pattern}[\s:–—-]*(?:d[aeo]\s+)?)+", re.IGNORECASE)
ROTULO = re.compile(r"__\w+__")
RODAPE = re.compile(
    r"^(?:edic\s*[˜~]?\s*ao\s+[\d.]+\s*[-–—|]\s*ano\s+\d+"
    r"|p\s*[´']?\s*agina:?\s+\d+(?:\s+de\s+\d+)?"
    r"|certi\s*fic.*digital:.*|vers.*dispon.*em:.*"
    r"|https?://doem\.org\.br/ba/barradochoca/?"
    r"|[-–—]?\s*diario(?:\s+oficial)?"
    r"|documento assinado digitalmente conforme mp\b.*)(?:\s+.*)?$"
)
INDICE = re.compile(r"^indice(?:\s+(?:do diario|da edicao))?$")
NUMERO_AVULSO = re.compile(
    r"^(\d+(?:\.\d{3})*)(?:(?:\s*/\s*|\s+de\s+)(\d{4}))?(?![\d/])(?=\s|$|[-–—])"
)
TIPOS_LEI = {"leis-ordinarias", "leis-complementares"}
MARCA_OCR = r"n(?:\s*[.oq°º])*(?:0(?=\s))?\s*"
LEI_NUMERADA = re.compile(
    rf"(?P<tipo>lei(?:\s+(?:complementar(?:\s+municipal)?|ordinaria|municipal))?)"
    rf"\s+(?:{MARCA_OCR}|-\s*)?(?P<numero>[0-9]+(?:\.[0-9]{{3}})*)"
    r"(?:\s*/\s*(?P<ano>[0-9]{4}))?"
)
DATA_LEI = re.compile(
    r"\s*[,.:–—-]?\s*(?:de\s+)?(?P<dia>\d{1,2})(?:o|°)?\s+"
    r"(?:de\s+)?(?P<mes>" + "|".join(_linha(mes) for mes in MESES)
    + r")\s+(?:de\s+)?(?P<ano>\d{4})\s*[.;:]?"
)
EPIGRAFE_OUTRO_ATO = re.compile(
    r"^(?:(?:extrato|aviso|edital)(?:\s+(?:d[aoe]\s+.+|n[.oq°º]*\s*\d.*))?"
    r"|(?:decreto|portaria|resolucao)(?:\s+(?:legislativ[oa]|municipal|contabil))?"
    r"\s+(?:n[.oq°º]*\s*)?\d.*)$"
)
PREAMBULO_LEI = re.compile(
    r"(?:o|a)\s+(?:prefeit[oa]|camara|presidente)\b|faco saber\b"
)
ASSINATURA = re.compile(
    r"^(?:prefeit[oa](?:\s+(?:municipal|em exercicio|constitucional))?"
    r"|presidente da camara|vice-prefeit[oa](?: municipal)?)[. ]*$"
)
TIMBRE = re.compile(
    r"^(?:estado da bahia|prefeitura municipal(?: de barra do choca)?|"
    r"municipio de barra do choca|gabinete do prefeito|cnpj\s*[:-]?\s*[\d./-]+|av\. (?:presidente )?getulio vargas.*"
    r"|avenida getulio vargas.*|praca do comercio,.*|e-mail:.*|fone/fax:.*)$"
)
ORCAMENTARIA = re.compile(
    r"plano plurianual|diretrizes orcamentari|estima a receita e fixa a despesa"
    r"|orcamento anual|\b(?:ppa|loa|ldo)\b"
)
ANEXO = re.compile(r"^(?:anexo(?:s)?(?:\s|$)|ppa(?:\s+\d{4}.*)?$|a dimensao estrategica no ppa)")
LIMITE_EPIGRAFE = 5
JANELA_PREAMBULO = 24
ARTIGO_ORDINAL_OCR = re.compile(r"(?im)^(\s*art\.?[ 	]*[1-9])q(?=[\s.:-]|$)")


def _epigrafe(linha: str):
    return EPIGRAFE.match(PREFIXO_REVISAO.sub("", linha))


def _chave_epigrafe(linha: str):
    epigrafe = _epigrafe(linha)
    if epigrafe and epigrafe["numero"]:
        tipo = next(slug for i, (_, _, slug) in enumerate(TIPOS) if epigrafe[f"t{i}"])
        return tipo, int(epigrafe["numero"].replace(".", "")), epigrafe["ano"]
    return None


def _chave_esperada(ato):
    titulo = PREFIXO_REVISAO.sub("", _linha(ato["titulo"]))
    lei = LEI_NUMERADA.match(titulo)
    if lei and not titulo[lei.end():lei.end() + 1].isdigit():
        tipo = "leis-complementares" if "complementar" in lei["tipo"] else "leis-ordinarias"
        return tipo, int(lei["numero"].replace(".", "")), lei["ano"]
    chave = _chave_epigrafe(titulo)
    if chave:
        return chave
    tipo = TIPO_CADERNO.get(_linha(ato["caderno"]))
    numero = NUMERO_AVULSO.match(titulo)
    if tipo and numero:
        return tipo, int(numero[1].replace(".", "")), numero[2]
    return None


def _chaves_compativeis(a, b):
    return a and b and a[:2] == b[:2] and (a[2] == b[2] or not a[2] or not b[2])


def _numeros_agrupados(titulo):
    plural = re.match(r"^(?:republicacao\s+d[aeo]s?\s+)?leis\s+(?=n[.oq°º]*\s*\d|\d)", _linha(titulo))
    if not plural:
        return ()
    lista = re.match(
        rf"(?:{MARCA_OCR})?\d+(?:(?:\s*[,/]\s*|\s+e\s+|\s+(?=n))(?:{MARCA_OCR})?\d+)*",
        _linha(titulo)[plural.end():],
    )
    return tuple(int(n) for n in re.findall(r"\d+", lista[0]))


def _limpar_pagina(texto: str) -> list[str]:
    linhas = [linha.strip() for linha in texto.splitlines()]
    comparaveis = [_linha(linha) for linha in linhas]
    rodape = {i for i, linha in enumerate(comparaveis) if RODAPE.fullmatch(linha)}
    for i in range(len(linhas) - 1):
        if comparaveis[i:i + 2] == ["prefeitura municipal", "de barra do choca"]:
            rodape.update((i, i + 1))
    return [
        linha for i, linha in enumerate(linhas)
        if linha and i not in rodape and not (
            DATA.fullmatch(linha) and (i - 1 in rodape or i + 1 in rodape)
        )
    ]


def _cabecalho_lei(janela, identidades):
    if not re.match(r"^(?:LEI\b|REPUBLICA|RETIFICA)", janela[0]):
        return None
    for n in range(1, len(janela) + 1):
        bruto = PREFIXO_REVISAO.sub("", _linha(" ".join(janela[:n])))
        lei = LEI_NUMERADA.match(bruto)
        if not lei:
            continue
        tipo = lei["tipo"]
        slug = "leis-complementares" if "complementar" in tipo else "leis-ordinarias"
        numero, ano = lei["numero"], lei["ano"]
        chave = slug, int(numero.replace(".", "")), ano
        resto = bruto[lei.end():]
        data = DATA_LEI.fullmatch(resto)
        if data:
            try:
                mes = next(i for nome, i in MESES.items() if _linha(nome) == data["mes"])
                date(int(data["ano"]), mes, int(data["dia"]))
            except ValueError:
                return None
            tipos = {"lei ordinaria": "LEI ORDINÁRIA"}
            tipo_exibido = tipos.get(tipo, tipo.upper())
            sufixo = f"/{ano}" if ano else ""
            original = " ".join(janela[:n])
            if _chave_epigrafe(_linha(original)) == chave and DATA.search(original):
                return n, original, (*chave[:2], ano or data["ano"])
            cabecalho = f"{tipo_exibido} Nº {numero}{sufixo} DE {data['dia']} DE {data['mes'].upper()} DE {data['ano']}"
            if data["mes"] == "marco":
                cabecalho = cabecalho.replace(" MARCO ", " MARÇO ")
            return n, cabecalho, (*chave[:2], ano or data["ano"])
    if not lei or resto.strip():
        # A janela pode conter o corpo após uma epígrafe sem data.
        bruto = _linha(janela[0])
        lei = LEI_NUMERADA.fullmatch(bruto)
        if not lei:
            return None
        tipo = lei["tipo"]
        slug = "leis-complementares" if "complementar" in tipo else "leis-ordinarias"
        numero, ano = lei["numero"], lei["ano"]
        chave = slug, int(numero.replace(".", "")), ano
    if any(_chaves_compativeis(chave, identidade) for identidade in identidades):
        original = janela[0]
        if _chave_epigrafe(_linha(original)) != chave:
            original = f"{tipo.upper()} Nº {numero}" + (f"/{ano}" if ano else "")
        return 1, original, chave
    return None


def _artigo(linha):
    return ARTIGO.match(ARTIGO_ORDINAL_OCR.sub(r"\g<1>º", linha))


def _trecho_lei(titulo, trecho):
    """Preserva o articulado e registra as páginas dos anexos orçamentários."""
    abertura = " ".join(_linha(linha) for _, linha in trecho[:JANELA_PREAMBULO])
    orcamentaria = ORCAMENTARIA.search(abertura)
    artigos = [i for i, (_, linha) in enumerate(trecho) if _artigo(linha)]
    if not artigos:
        return trecho
    assinaturas = [i for i, (_, linha) in enumerate(trecho) if i > artigos[-1]
                   and ASSINATURA.fullmatch(_linha(linha))]
    if orcamentaria or ORCAMENTARIA.search(_linha(titulo)):
        inicio = assinaturas[0] + 1 if assinaturas else artigos[-1] + 1
        anexo = next((i for i in range(inicio, len(trecho)) if ANEXO.match(_linha(trecho[i][1]))), None)
        if anexo is not None:
            pagina_inicio = trecho[anexo][0]
            pagina_fim = trecho[-1][0]
            corte = inicio if assinaturas else anexo
            nota = f"[anexos omitidos — ver PDF original, p. {pagina_inicio}-{pagina_fim}]"
            return [*trecho[:corte], (pagina_fim, nota)]
    if assinaturas and not orcamentaria:
        fim = assinaturas[-1] + 1
        if not any(ANEXO.match(_linha(linha)) for _, linha in trecho[fim:]):
            return trecho[:fim]
    return trecho


def separar_atos(paginas: list[str], atos_esperados: list[dict[str, str]]) -> list[Ato]:
    """Separa atos pelos títulos do índice e pelas epígrafes do corpo."""
    esperados = [(ato, _linha(ato["titulo"]), _chave_esperada(ato),
                  _numeros_agrupados(ato["titulo"])) for ato in atos_esperados]
    titulos = {titulo for _, titulo, _, _ in esperados}
    titulos_indice = set()
    identidades = [chave for _, _, chave, _ in esperados if chave]
    linhas = []
    for pagina, texto in enumerate(paginas, 1):
        limpas = _limpar_pagina(texto)
        normalizadas = [_linha(linha) for linha in limpas]
        if any(INDICE.fullmatch(linha) for linha in normalizadas[:6]):
            # O índice pode quebrar o mesmo título em várias linhas.
            for i in range(len(normalizadas)):
                for n in range(1, min(LIMITE_EPIGRAFE, len(normalizadas) - i) + 1):
                    entrada = " ".join(normalizadas[i:i + n])
                    titulo = re.split(r"\s+(?:\.\s*){3,}", entrada, maxsplit=1)[0]
                    if len(titulo.split()) > 1 and not INDICE.fullmatch(titulo):
                        titulos_indice.add(titulo)
            continue
        linhas.extend((pagina, linha, normalizada) for linha, normalizada in zip(limpas, normalizadas)
                      if not TIMBRE.fullmatch(normalizada))

    limites = []
    primeira_linha = 0
    for i, (pagina, texto, linha) in enumerate(linhas):
        if not i or linhas[i - 1][0] != pagina:
            primeira_linha = i
        if limites and i < limites[-1][1]:
            continue
        janela = [t for p, t, _ in linhas[i:i + LIMITE_EPIGRAFE] if p == pagina]
        if re.match(r"^lei(?:\s|$)", linha):
            lei = _cabecalho_lei(janela, identidades)
        elif re.match(rf"^{MARCA_OCR}\d", linha):
            lei = _cabecalho_lei(["LEI " + janela[0], *janela[1:]], identidades)
            if lei and not any(_chaves_compativeis(lei[2], chave) for chave in identidades):
                lei = None
        else:
            lei = None
        chave = _chave_epigrafe(linha)
        fim, cabecalho = i + 1, texto
        if lei:
            n, cabecalho, chave = lei
            fim = i + n
        elif chave and chave[0] in TIPOS_LEI:
            # Uma referência à lei, mesmo com número, não delimita outro ato.
            chave = None
        elif not chave and _epigrafe(linha) and not linha.startswith("lei"):
            for n in (2, 3):
                chave = _chave_epigrafe(_linha(" ".join(janela[:n])))
                if chave:
                    fim, cabecalho = i + n, " ".join(janela[:n])
                    break
        titulos_pagina = titulos | titulos_indice if i == primeira_linha else titulos
        if not chave and linha not in titulos_pagina:
            for n in range(2, len(janela) + 1):
                composto = _linha(" ".join(janela[:n]))
                if composto in titulos_pagina:
                    linha, fim = composto, i + n
                    break
        if (chave or ROTULO.fullmatch(linha) or linha in ("lei organica", "lei organica do municipio")
                or (linha in titulos_pagina and linha not in TIPO_CADERNO and linha != "leis")
                or (texto.replace("º", "").isupper() and EPIGRAFE_OUTRO_ATO.fullmatch(linha))):
            limites.append((i, fim, linha, chave, cabecalho))

    candidatos = []
    for (inicio, fim, titulo, chave, cabecalho), proximo in zip(
        limites, [*limites[1:], (len(linhas),)]
    ):
        trecho = [(p, t) for p, t, _ in linhas[fim:proximo[0]]]
        if not trecho or not (chave or _epigrafe(titulo)) or not any(_artigo(t) for _, t in trecho):
            continue
        if chave and chave[0] in TIPOS_LEI:
            # O primeiro artigo ou o preâmbulo deve estar perto da epígrafe.
            entrada = trecho[:JANELA_PREAMBULO]
            if not any(_artigo(t) or PREAMBULO_LEI.match(_linha(t)) for _, t in entrada):
                continue
        candidatos.append((titulo, chave, cabecalho, linhas[inicio][0], trecho))

    resultado = []
    usados = set()
    grupos = {}
    for j, (ato, esperado, identidade, numeros) in enumerate(esperados):
        for i, (titulo, chave, cabecalho, pagina, trecho) in enumerate(candidatos):
            if i in usados:
                continue
            if (esperado == titulo and (not identidade or not chave)
                    or _chaves_compativeis(chave, identidade)
                    or chave and chave[0] in TIPOS_LEI and chave[1] in numeros):
                grupos.setdefault(j, []).append(i)
                usados.add(i)
                if not numeros:
                    break
    for j, (ato, _, identidade, numeros) in enumerate(esperados):
        if identidade or numeros or TIPO_CADERNO.get(_linha(ato["caderno"])) not in TIPOS_LEI:
            continue
        for i, (_, chave, _, _, _) in enumerate(candidatos):
            if i not in usados and chave and chave[0] in TIPOS_LEI:
                if _linha(ato["caderno"]) == "lei" or chave[0] == TIPO_CADERNO[_linha(ato["caderno"])]:
                    grupos.setdefault(j, []).append(i)
                    usados.add(i)
    for j, indices in grupos.items():
        ato, _, _, numeros = esperados[j]
        faltantes = tuple(n for n in numeros if not any(candidatos[i][1][1] == n for i in indices))
        for i in indices:
            _, chave, cabecalho, pagina, trecho = candidatos[i]
            if chave and chave[0] in TIPOS_LEI:
                trecho = _trecho_lei(ato["titulo"], trecho)
            corpo = "\n".join(t for _, t in trecho)
            resultado.append(Ato(ato["caderno"], ato["titulo"], f"{cabecalho}\n{corpo}",
                                 pagina, trecho[-1][0], faltantes))
    return sorted(resultado, key=lambda ato: ato.pagina_inicial)


class _SemRedirecionar(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Validação e intervalo precisam acontecer antes de cada salto.
        return None


class ClienteDOEM:
    """Centraliza as requisições DOEM e limita os destinos inclusive nos redirects."""

    def __init__(self, intervalo: float = INTERVALO, curl_ssl: bool = False):
        if not math.isfinite(intervalo) or intervalo < 0:
            raise ValueError("O intervalo deve ser finito e não negativo")
        self.intervalo = intervalo
        self.curl_ssl = curl_ssl
        self.ultimo_inicio = None
        self.opener = build_opener(_SemRedirecionar())

    def _aguardar(self):
        agora = time.monotonic()
        if self.ultimo_inicio is not None:
            espera = self.intervalo - (agora - self.ultimo_inicio)
            if espera > 0:
                time.sleep(espera)
        self.ultimo_inicio = time.monotonic()

    def _urllib(self, url):
        try:
            with self.opener.open(Request(url, headers={"User-Agent": USER_AGENT}),
                                  timeout=TIMEOUT) as resposta:
                return resposta.status, None, resposta.read()
        except HTTPError as erro:
            with erro:
                return erro.code, erro.headers.get("Location"), b""

    def _curl(self, url):
        # curl não segue redirects. O próximo destino passa pela mesma validação.
        processo = subprocess.run(
            ["curl.exe", "--disable", "-sS", "--max-time", str(TIMEOUT), "-A", USER_AGENT,
             "--write-out", "\n%{http_code}\n%{redirect_url}", "--", url],
            capture_output=True, timeout=TIMEOUT + 1, check=False, creationflags=SEM_JANELA,
        )
        if processo.returncode == 28:
            raise TimeoutError("Tempo limite do curl")
        if processo.returncode:
            raise OSError(f"curl.exe falhou (código {processo.returncode})")
        corpo, codigo, destino = processo.stdout.rsplit(b"\n", 2)
        return int(codigo), destino.decode("utf-8"), corpo

    def _requisitar(self, url):
        self._aguardar()
        try:
            return self._urllib(url)
        except (URLError, ssl.SSLError) as erro:
            if not self.curl_ssl or not isinstance(getattr(erro, "reason", erro), ssl.SSLError):
                raise
            self._aguardar()
            return self._curl(url)

    def baixar(self, url: str) -> bytes:
        for salto in range(MAX_REDIRECIONAMENTOS + 1):
            _url_doem(url)
            for tentativa in range(TENTATIVAS):
                try:
                    status, destino, corpo = self._requisitar(url)
                    if not 500 <= status <= 599:
                        break
                    motivo = f"HTTP {status}"
                except (URLError, TimeoutError, subprocess.TimeoutExpired) as erro:
                    if not isinstance(getattr(erro, "reason", erro),
                                      (TimeoutError, subprocess.TimeoutExpired)):
                        raise
                    motivo = "tempo limite excedido"
                if tentativa + 1 == TENTATIVAS:
                    raise OSError(f"Falha na requisição ao DOEM: {motivo}")
                time.sleep(2 ** tentativa)
            if 200 <= status < 300:
                return corpo
            if status not in REDIRECIONAMENTOS or not destino:
                raise OSError(f"DOEM retornou HTTP {status}")
            url = _url_doem(urljoin(url, destino))
        raise OSError("O DOEM excedeu o limite de redirecionamentos")


def _gravar_atomico(destino: Path, conteudo: bytes, *, exclusivo=False):
    destino.parent.mkdir(parents=True, exist_ok=True)
    temporario = None
    try:
        with NamedTemporaryFile(dir=destino.parent, delete=False) as arquivo:
            temporario = Path(arquivo.name)
            arquivo.write(conteudo)
        if exclusivo:
            # Publica o arquivo completo sem substituir um destino criado em paralelo.
            os.link(temporario, destino)
        else:
            temporario.replace(destino)
    finally:
        if temporario is not None:
            temporario.unlink(missing_ok=True)


class _Cache:
    def __init__(self, pasta: Path, cliente: ClienteDOEM | None, somente_leitura: bool):
        self.pasta = pasta
        self.cliente = cliente
        self.somente_leitura = somente_leitura

    def _obter(self, url, extensao):
        _url_doem(url)
        caminho = self.pasta / (sha256(url.encode("utf-8")).hexdigest() + extensao)
        if caminho.is_file():
            return caminho, caminho.read_bytes() if extensao == ".html" else None
        if self.cliente is None:
            raise FileNotFoundError(f"arquivo ausente no cache DOEM: {extensao} da URL {url}")
        dados = self.cliente.baixar(url)
        if extensao == ".pdf" and b"%PDF-" not in dados[:1024]:
            raise ValueError("O link do visualizador não retornou um PDF")
        if not self.somente_leitura:
            _gravar_atomico(caminho, dados)
        return caminho, dados

    def html(self, url):
        _, dados = self._obter(url, ".html")
        return dados.decode("utf-8-sig")

    def pdf(self, url):
        caminho, _ = self._obter(url, ".pdf")
        return caminho


def _paginas_pdf(caminho: Path) -> list[str]:
    with caminho.open("rb") as arquivo:
        paginas = PdfReader(arquivo).pages
        if len(paginas) != 1:
            # O importador agrega o texto e já não distingue as quebras de página.
            return [pagina.extract_text() for pagina in paginas]
    return [extrair_texto(caminho)]


def _pagina_continua_ato(texto):
    # Um rótulo PDF pode anunciar o próximo caderno sobre a imagem da
    # continuação da lei. A ordem do OCR distingue o corpo do rótulo.
    for linha in _limpar_pagina(texto):
        comparavel = _linha(linha)
        if (LEI_NUMERADA.match(comparavel) or EPIGRAFE_OUTRO_ATO.match(comparavel)
                or PREAMBULO_LEI.match(comparavel)):
            return False
        artigo = _artigo(linha)
        if artigo:
            return int(artigo["numero"]) not in (1, 10, 12, 19)
    return False


def _completar_ocr(caminho: Path, cache: Path, paginas: list[str], *, cache_gravavel=True):
    candidatas = [n for n, texto in enumerate(paginas, 1) if precisa_ocr(texto)]
    # Rótulos longos e a certificação eletrônica podem esconder páginas sem texto do ato.
    adicionais = {
        n for n, texto in enumerate(paginas, 1)
        if not ARTIGO.search(texto) and any(ROTULO.fullmatch(l.strip()) for l in texto.splitlines())
        and not any(INDICE.fullmatch(_linha(l)) for l in texto.splitlines())
    }.difference(candidatas)
    candidatas.extend(sorted(adicionais))
    if not candidatas:
        return paginas, set(), None
    digest = sha256()
    with caminho.open("rb") as arquivo:
        for bloco in iter(lambda: arquivo.read(65536), b""):
            digest.update(bloco)
    hash_pdf = digest.hexdigest()
    arquivos = {n: cache / "ocr" / f"{hash_pdf}-p{n}.txt" for n in candidatas}
    textos = {n: arq.read_text(encoding="utf-8") for n, arq in arquivos.items() if arq.is_file()}
    # Um cache antigo pode conter vazio para páginas que o OCR então pulava.
    for n in adicionais:
        if n not in textos or not textos[n].strip():
            arquivos[n] = cache / "ocr" / f"{hash_pdf}-rotulo-p{n}.txt"
            textos.pop(n, None)
            if arquivos[n].is_file():
                textos[n] = arquivos[n].read_text(encoding="utf-8")
    faltantes = arquivos.keys() - textos.keys()
    motivo = None
    if faltantes:
        try:
            reconhecidas = ocr_pdf(caminho, paginas=faltantes, forcar=True) if adicionais & faltantes else (
                ocr_pdf(caminho, paginas=faltantes)
            )
        except OcrIndisponivel as erro:
            motivo = str(erro)
        else:
            for n in faltantes:
                texto = reconhecidas[n - 1]
                if cache_gravavel:
                    _gravar_atomico(arquivos[n], texto.encode("utf-8"))
                textos[n] = texto
    usadas = {n for n, texto in textos.items() if texto.strip()}
    combinadas = [
        textos[n] if n in usadas and _pagina_continua_ato(textos[n])
        else f"{texto}\n{textos[n]}" if n in usadas else texto
        for n, texto in enumerate(paginas, 1)
    ]
    return combinadas, usadas, motivo


def _revisao(titulo: str) -> str | None:
    revisao = REVISAO.search(_linha(titulo))
    if revisao:
        return "republicação" if revisao[0].startswith("republic") else "retificação"
    return None


ARTIGO_DEZENA_OCR = re.compile(r"(?im)^([ \t]*art\.?[ \t]+)([1-9])0(?=[\s.:-]|$)")


def _normalizar_rotulos_ocr(texto: str) -> str:
    epigrafe = EPIGRAFE.match(texto.partition("\n")[0])
    if epigrafe and epigrafe["numero"]:
        inicio, fim = epigrafe.end("tipo"), epigrafe.start("numero")
        if texto[inicio:fim].strip().lower() == "no":
            texto = f"{texto[:inicio]} Nº {texto[fim:]}"
    texto = ARTIGO_ORDINAL_OCR.sub(r"\g<1>º", texto)
    encontrados = list(ARTIGO.finditer(texto))
    numeros = [int(artigo["numero"]) for artigo in encontrados]
    # A sequência 10, 20, 30... desde o primeiro artigo indica º lido como 0.
    # Um Art. 10 isolado pode ser legítimo.
    if len(numeros) >= 2 and numeros == list(range(10, 10 * (len(numeros) + 1), 10)):
        return ARTIGO_DEZENA_OCR.sub(r"\g<1>\g<2>º", texto)
    return texto


def _documento(ato: Ato, edicao: Edicao, url_pdf: str, usou_ocr: bool = False):
    texto = _normalizar_rotulos_ocr(ato.texto) if usou_ocr else ato.texto
    dados = detectar_metadados(PREFIXO_REVISAO.sub("", texto))
    if not dados["tipo_slug"]:
        raise ValueError("Tipo de norma não identificado na epígrafe")
    esperado = _chave_esperada({"caderno": ato.caderno, "titulo": ato.titulo})
    numero = dados["numero"]
    ano_esperado = esperado[2] if esperado and numero and esperado[1] == int(numero) else None
    tipo = dados["tipo_slug"]
    ano = dados["ano"] or ano_esperado or SEM_ANO
    numero_arquivo = numero or SEM_NUMERO
    corpo = normalizar_artigos(texto)
    nome = f"{tipo}-{numero_arquivo}-{ano}"
    if not numero or ano == SEM_ANO:
        nome += "-" + sha256(corpo.encode("utf-8")).hexdigest()[:12]
    pasta = Path("municipais", config.UF_FOCO, config.MUNICIPIO_FOCO, tipo, ano)
    paginas = str(ato.pagina_inicial)
    if ato.pagina_final != ato.pagina_inicial:
        paginas += f"-{ato.pagina_final}"
    numero_edicao = format(edicao.numero, ",").replace(",", ".")
    publicado = date.fromisoformat(edicao.data).strftime("%d/%m/%Y")
    cabecalho = {
        "titulo": dados["titulo"],
        "tipo": dados["tipo"],
        "numero": numero,
        "data": date.fromisoformat(dados["data"]) if dados["data"] else None,
        "ementa": dados["ementa"],
        "municipio": config.MUNICIPIO_FOCO_NOME,
        "uf": config.UF_FOCO,
        "codigo_ibge": CODIGO_IBGE,
        "fonte": f"{url_pdf.split('#', 1)[0]}#page={ato.pagina_inicial}",
        "publicacao": f"DOEM Edição {numero_edicao} de {publicado}, p. {paginas}",
        "baixado_em": date.today(),
        "revogada": None,
        "versao_texto": VERSAO_OCR if usou_ocr else VERSAO_TEXTO,
    }
    return pasta / f"{nome}.md", _markdown(cabecalho, corpo)


def _gravar_ato(saida, ato, edicao, url_pdf, usou_ocr):
    relativo, markdown = _documento(ato, edicao, url_pdf, usou_ocr)
    destino = saida / relativo
    tipo, ano = relativo.parts[-3:-1]
    padrao = re.compile(rf"{re.escape(tipo)}-([0-9]+)-{ano}\.md")
    identificador = padrao.fullmatch(relativo.name)
    # O nome do arquivo pode trazer o número com zeros à esquerda.
    candidatos = destino.parent.glob(f"{tipo}-*-{ano}.md") if identificador else ()
    for inicial in candidatos:
        anterior = padrao.fullmatch(inicial.name)
        if anterior and int(anterior[1]) == int(identificador[1]) and inicial.is_file():
            return "duplicado", inicial.relative_to(saida).as_posix()
    try:
        _gravar_atomico(destino, markdown.encode("utf-8"), exclusivo=True)
    except FileExistsError:
        return "duplicado", relativo.as_posix()
    return "gravado", relativo.as_posix()


ERROS_COLETA = (OSError, ValueError, PyPdfError, subprocess.SubprocessError, SyntaxError)


def _resultado(esperado, estado, **detalhes):
    resultado = {**esperado, "estado": estado, **detalhes}
    revisao = _revisao(esperado["titulo"])
    if revisao:
        resultado["revisao"] = revisao
    return resultado


def _arquivo_disponivel(resultado, saida):
    if resultado.get("estado") not in ("gravado", "duplicado"):
        return False
    arquivos = resultado.get("resultados", [resultado])
    return all("arquivo" in item and (saida / item["arquivo"]).is_file() for item in arquivos)


def _pendentes(edicao, selecionados, anteriores, saida):
    for esperado in edicao.atos:
        if _linha(esperado["caderno"]) not in selecionados:
            continue
        chave = json.dumps(esperado, ensure_ascii=False, sort_keys=True)
        if not _arquivo_disponivel(anteriores.get(chave, {}), saida):
            yield chave, esperado


def _coletar_edicao(cache, edicao, pendentes, saida, anteriores=None):
    try:
        url_pdf = extrair_url_pdf(cache.html(edicao.url_previsualizar))
        caminho_pdf = cache.pdf(url_pdf)
        paginas, paginas_ocr, erro_ocr = _completar_ocr(
            caminho_pdf, cache.pasta, _paginas_pdf(caminho_pdf),
            cache_gravavel=not cache.somente_leitura,
        )
        extraidos = {}
        for ato in separar_atos(paginas, edicao.atos):
            extraidos.setdefault((ato.caderno, ato.titulo), []).append(ato)
    except ERROS_COLETA as erro:
        for chave, esperado in pendentes:
            yield chave, _resultado(esperado, "falha", motivo=str(erro))
        return
    tem_artigos = any(ARTIGO.search(pagina) for pagina in paginas)
    for chave, esperado in pendentes:
        atos = extraidos.get((esperado["caderno"], esperado["titulo"]), [])
        if not atos:
            motivo = erro_ocr or (NAO_LOCALIZADO if tem_artigos else SEM_TEXTO)
            yield chave, _resultado(esperado, "falha", motivo=motivo)
            continue
        anteriores_chave = (anteriores or {}).get(chave, {}).get("resultados", [])
        concluidos = {item.get("epigrafe"): item for item in anteriores_chave
                      if _arquivo_disponivel(item, saida)}
        resultados = []
        for ato in atos:
            epigrafe = ato.texto.partition("\n")[0]
            if epigrafe in concluidos:
                resultados.append(concluidos[epigrafe])
                continue
            try:
                usou_ocr = bool(paginas_ocr.intersection(range(ato.pagina_inicial, ato.pagina_final + 1)))
                estado, arquivo = _gravar_ato(saida, ato, edicao, url_pdf, usou_ocr)
                resultados.append(_resultado(esperado, estado, arquivo=arquivo, pagina=ato.pagina_inicial,
                                             ocr=usou_ocr, epigrafe=epigrafe))
            except ERROS_COLETA as erro:
                resultados.append(_resultado(esperado, "falha", motivo=str(erro), epigrafe=epigrafe))
        for numero in atos[0].numeros_faltantes:
            resultados.append(_resultado(esperado, "falha", motivo=f"{NAO_LOCALIZADO}: lei {numero}"))
        if len(resultados) == 1:
            yield chave, resultados[0]
            continue
        estados = {item["estado"] for item in resultados}
        estado = next(e for e in ("falha", "gravado", "duplicado") if e in estados)
        yield chave, _resultado(esperado, estado, resultados=resultados)


def _salvar_manifesto(caminho, manifesto):
    dados = json.dumps(manifesto, ensure_ascii=False, indent=2) + "\n"
    _gravar_atomico(caminho, dados.encode("utf-8"))


def _slug(nome):
    return _linha(nome).replace(" ", "-")


def _contabilizar(anteriores, chave, resultado, contagem):
    anterior = anteriores.get(chave, {}).get("resultados", [])
    anteriores[chave] = resultado
    for item in resultado.get("resultados", [resultado]):
        estado = item["estado"]
        if estado != "falha" and item in anterior:
            continue
        contagem[estado] += 1
        motivo = f" ({item['motivo']})" if "motivo" in item else ""
        print(f"  {estado} | {item.get('epigrafe', item['titulo'])}{motivo}")


def _resumo(contagem, dry_run=False):
    print(f"Resumo — edições: {contagem['edições']}, atos gravados: {contagem['gravado']}, "
          f"duplicados: {contagem['duplicado']}, falhas: {contagem['falha']}"
          + (f", previstos: {contagem['previstos']}" if dry_run else ""))
    return int(contagem["falha"] > 0)


def _reprocessar(args, manifesto, caminho_manifesto, destino):
    cache = _Cache(args.cache, None, somente_leitura=True)
    selecionados = {_linha(nome) for nome in args.cadernos.split(",") if nome.strip()} if args.cadernos else {
        _linha(nome.replace("-", " ")) for nome in CADERNOS_PADRAO
    } | {"lei ordinaria", "emenda a lei organica"}
    if args.incluir_decretos:
        selecionados.add("decreto")
    contagem = Counter()
    for codigo, registro in destino["edicoes"].items():
        publicado = date.fromisoformat(registro["data"])
        if not max(INICIO, date(args.de, 1, 1)) <= publicado <= min(FIM, date(args.ate, 12, 31)):
            continue
        anteriores = registro["atos"]
        atos = [json.loads(chave) for chave in anteriores]
        pendentes = [(chave, json.loads(chave)) for chave, ato in anteriores.items()
                     if ato["estado"] == "falha" and _linha(ato["caderno"]) in selecionados]
        if not pendentes:
            continue
        edicao = Edicao(registro["numero"], 0, registro["data"], codigo,
                       f"{BASE}/diarios/previsualizar/{codigo}", atos)
        contagem["edições"] += 1
        print(f"Edição {edicao.numero} ({edicao.data})")
        for chave, resultado in _coletar_edicao(cache, edicao, pendentes, args.saida, anteriores):
            _contabilizar(anteriores, chave, resultado, contagem)
        _salvar_manifesto(caminho_manifesto, manifesto)
    return _resumo(contagem)


def _coletar(args, parser):
    caminho_manifesto = args.cache.parent / "manifesto.json"
    manifesto = {}
    if not args.dry_run and caminho_manifesto.is_file():
        manifesto = json.loads(caminho_manifesto.read_text(encoding="utf-8"))
    destino = manifesto.setdefault("saidas", {}).setdefault(
        str(args.saida.resolve()), {"edicoes": {}, "falhas_busca": {}}
    )
    if args.reprocessar_falhas:
        return _reprocessar(args, manifesto, caminho_manifesto, destino)
    cache = _Cache(args.cache, ClienteDOEM(args.intervalo, args.curl_ssl), args.dry_run)
    falhas_busca = destino["falhas_busca"]
    contagem = Counter()
    url = PESQUISA
    try:
        mapa = {_slug(nome): (nome, codigo) for nome, codigo in parse_cadernos(cache.html(url)).items()}
        if not mapa:
            raise ValueError("Filtro de cadernos ausente no DOEM")
        cadernos = set(filter(None, (_slug(nome) for nome in args.cadernos.split(",")))) if args.cadernos else set()
        if args.cadernos and (not cadernos or cadernos - mapa.keys()):
            parser.error(f"Cadernos disponíveis: {', '.join(sorted(mapa))}")
        if not args.cadernos:
            cadernos = set(CADERNOS_PADRAO) & mapa.keys()
            if "emenda-a-lei-organica" in mapa:
                cadernos.add("emenda-a-lei-organica")
        if args.incluir_decretos and "decreto" in mapa:
            cadernos.add("decreto")
        if not cadernos:
            raise ValueError("Nenhum caderno selecionado está disponível no DOEM")
        selecionados = {_linha(mapa[slug][0]) for slug in cadernos}
        consulta = [("cadernos_id[]", codigo) for codigo in sorted(mapa[slug][1] for slug in cadernos)]
        inicio = max(INICIO, date(args.de, 1, 1))
        fim = min(FIM, date(args.ate, 12, 31))
        falhas_busca.pop(url, None)
        pagina = 1
        vistas = set()
        while args.max_paginas is None or pagina <= args.max_paginas:
            url = f"{PESQUISA}?{urlencode([*consulta, ('page', pagina)])}"
            edicoes = parse_busca(cache.html(url))
            falhas_busca.pop(url, None)
            if not edicoes:
                break
            codigos = tuple(edicao.codigo for edicao in edicoes)
            if codigos in vistas:
                raise ValueError(f"O DOEM repetiu os resultados da página {pagina}")
            vistas.add(codigos)
            for edicao in edicoes:
                if not inicio.isoformat() <= edicao.data <= fim.isoformat():
                    continue
                registro = destino["edicoes"].get(edicao.codigo, {})
                anteriores = registro.get("atos", {})
                pendentes = list(_pendentes(edicao, selecionados, anteriores, args.saida))
                if not pendentes:
                    continue
                contagem["edições"] += 1
                print(f"Edição {edicao.numero} ({edicao.data})")
                if args.dry_run:
                    for _, esperado in pendentes:
                        print(f"  {esperado['caderno']} | {esperado['titulo']}")
                    contagem["previstos"] += len(pendentes)
                    continue
                destino["edicoes"][edicao.codigo] = {
                    "numero": edicao.numero, "data": edicao.data, "atos": anteriores,
                }
                for chave, resultado in _coletar_edicao(cache, edicao, pendentes, args.saida, anteriores):
                    _contabilizar(anteriores, chave, resultado, contagem)
                _salvar_manifesto(caminho_manifesto, manifesto)
            pagina += 1
    except ERROS_COLETA as erro:
        falhas_busca[url] = str(erro)
        contagem["falha"] += 1
        print(f"Falha na coleta: {erro}")
    if not args.dry_run:
        _salvar_manifesto(caminho_manifesto, manifesto)
    return _resumo(contagem, args.dry_run)


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="python -m leis coletar-doem", description=__doc__)
    parser.add_argument("--cadernos", help="Nomes dos cadernos separados por vírgula")
    parser.add_argument("--incluir-decretos", action="store_true")
    parser.add_argument("--max-paginas", type=int, metavar="N")
    parser.add_argument("--de", type=int, default=INICIO.year, metavar="AAAA")
    parser.add_argument("--ate", type=int, default=FIM.year, metavar="AAAA")
    parser.add_argument("--intervalo", type=float, default=INTERVALO, metavar="SEGUNDOS")
    parser.add_argument("--curl-ssl", action="store_true", help="Usa curl.exe se urllib falhar com SSL")
    modo = parser.add_mutually_exclusive_group()
    modo.add_argument("--dry-run", action="store_true", help="Lista atos sem baixar PDFs nem gravar arquivos")
    modo.add_argument("--reprocessar-falhas", action="store_true",
                      help="Retenta somente falhas do manifesto usando PDFs e OCR em cache, sem rede")
    parser.add_argument("--saida", type=Path, default=config.EXTRA, metavar="DIR")
    parser.add_argument("--cache", type=Path, default=config.DADOS / "doem" / "cache", metavar="DIR")
    args = parser.parse_args(argv)
    if not INICIO.year <= args.de <= args.ate <= FIM.year:
        parser.error(f"Use anos entre {INICIO.year} e {FIM.year}, com --de menor ou igual a --ate")
    if args.max_paginas is not None and args.max_paginas < 1:
        parser.error("--max-paginas deve ser maior que zero")
    if not math.isfinite(args.intervalo) or args.intervalo < 0:
        parser.error("--intervalo deve ser finito e não negativo")
    try:
        return _coletar(args, parser)
    except (OSError, ValueError) as erro:
        print(f"Falha no manifesto: {erro}", file=sys.stderr)
        return 1
