# Fontes oficiais — legislação de Barra do Choça (BA)

Código IBGE: **2902906**. O leis.org/LeisMunicipais bloqueiam coleta automatizada (termos de uso e robots) — não usar.

| Prioridade | Fonte | Uso |
|---|---|---|
| 1 | Prefeitura — Imprensa Oficial (IO/SAI): https://diario.io.org.br/69 · https://portal.io.org.br/ba/barradochoca/leis-atos-normativos | PDFs individuais de leis/decretos, mai/2023 → hoje |
| 2 | DOEM/IBDM (diário histórico): https://doem.org.br/ba/barradochoca/pesquisar | ~1.500 edições, jan/2018 → mar/2023 |
| 3 | Câmara: https://cmbarradochoca.ba.gov.br/ · https://transparencia.camarabarradochoca.ba.gov.br/leis-atos-normativos | Lei Orgânica, Regimento, Código de Ética, resoluções |
| 4 | Portal da Transparência: https://portaldatransparencia.barradochoca.ba.gov.br/v1/portal/barra-do-choca | PDFs de leis 2022–2023 |
| 5 | Catálogo IBDM: https://www.acessoinformacao.com.br/ba/barradochoca/legislacao/ | 29 registros |
| 6 | Querido Diário (API aberta): https://api.queridodiario.ok.org.br/gazettes?territory_ids=2902906 | testar para coleta de diários |
| — | e-SIC: https://www.acessoinformacao.com.br/ba/barradochoca/servico-de-informacao-ao-cidadao-sic/ | pedir acervo completo |

## Pendentes importantes (pedir via e-SIC ou baixar manualmente)
- Código Tributário — Lei 026/1997 e alterações
- Estatuto do Servidor — Lei 192/2011 e alterações
- Plano Diretor — Lei 62/2006 (com mapas e anexos)
- Código de Posturas, Código de Obras, leis complementares, normas anteriores a 2018

## Como adicionar
Coloque PDF/HTML/DOCX/TXT em `acervo/barra-do-choca/entrada/` e rode:
`python -m leis importar --fonte-url <URL>` (um arquivo por vez para registrar a URL) e `python -m leis indexar`.
