"""Ponto de entrada: python -m leis <comando> [opções]

Comandos:
  indexar    monta/atualiza o banco SQLite a partir dos .md      (leis.indexador.main)
  buscar     busca por termos/contexto                          (leis.busca.main)
  norma      mostra uma norma ou artigo                          (leis.busca.main_norma)
  dossie     gera arquivo de pesquisa sobre um tema (md/docx)    (leis.relatorios.main)
  app        abre a LIA, assistente local de legislação          (leis.app.servidor.main)
  memoria    memória da LIA no Obsidian (caminho|mostrar|registrar)  (leis.app.memoria.main)
  importar   importa leis de Barra do Choça (PDF/HTML/DOCX/TXT)  (leis.importar_municipal.main)
  coletar-doem  coleta leis do Diário Oficial (DOEM) 2018-2023   (leis.coletor_doem.main)
"""
from __future__ import annotations

import importlib
import sys

COMANDOS = {
    "indexar": ("leis.indexador", "main"),
    "buscar": ("leis.busca", "main"),
    "norma": ("leis.busca", "main_norma"),
    "dossie": ("leis.relatorios", "main"),
    "app": ("leis.app.servidor", "main"),
    "memoria": ("leis.app.memoria", "main"),
    "importar": ("leis.importar_municipal", "main"),
    "coletar-doem": ("leis.coletor_doem", "main"),
}


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help", "ajuda"):
        print(__doc__)
        return 0
    cmd, resto = argv[0], argv[1:]
    if cmd not in COMANDOS:
        print(f"Comando desconhecido: {cmd}\n{__doc__}", file=sys.stderr)
        return 2
    mod, fn = COMANDOS[cmd]
    return int(getattr(importlib.import_module(mod), fn)(resto) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
