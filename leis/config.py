"""Caminhos e constantes do sistema. Variável de ambiente LEIS_DADOS sobrescreve a pasta de dados."""
from __future__ import annotations

import os
from pathlib import Path

PROJETO = Path(__file__).resolve().parent.parent
DADOS = Path(os.environ.get("LEIS_DADOS", Path.home() / "leis-dados"))
FONTE = DADOS / "fonte"   # clone esparso de github.com/ctresb/leis
EXTRA = DADOS / "extra"   # normas importadas por nós (mesmo layout: municipais/BA/barra-do-choca/<tipo>/<ano>/*.md)
DB = Path(os.environ.get("LEIS_DB", DADOS / "leis.db"))
SCHEMA = Path(__file__).resolve().parent / "schema.sql"
SAIDAS = PROJETO / "saidas"   # resumos, dossiês e relatórios gerados
# Memória da LIA: nota no vault Obsidian "Super Cérebro" (LIA_VAULT / LIA_MEMORIA sobrescrevem).
VAULT = Path(os.environ.get("LIA_VAULT", Path.home() / "OneDrive" / "Documentos" / "Obsidian" / "Cérebro"))
MEMORIA_LIA = Path(os.environ.get("LIA_MEMORIA") or (
    VAULT / "03 Projetos" / "LIA - Memória.md" if VAULT.is_dir() else DADOS / "lia" / "memoria.md"))
ENTRADA_MUNICIPAL = PROJETO / "acervo" / "barra-do-choca" / "entrada"  # PDFs/HTML/DOCX/TXT a importar

MUNICIPIO_FOCO = "barra-do-choca"
MUNICIPIO_FOCO_NOME = "Barra do Choça"
UF_FOCO = "BA"

# Subpastas do repositório-fonte que são indexadas.
PASTAS_INDEXADAS = [
    "constituicao.md",
    "federal/leis-ordinarias",
    "federal/leis-complementares",
    "federal/emendas-constitucionais",
    "federal/decretos-lei",
    "federal/medidas-provisorias",
    "federal/leis-delegadas",
    "federal/leis-constitucionais",
    "estaduais/BA",
    "municipais/BA",
]

PESOS = {
    "constituicao": 2.5,
    "federal": 1.8,
    "estadual": 2.0,
    "municipal": 1.5,
    "municipal_foco": 3.0,
}
