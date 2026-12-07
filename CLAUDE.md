# Assistente de Legislação — Barra do Choça (BA), Bahia e Federal

Este projeto é um sistema local de pesquisa jurídica. Ao responder dúvidas jurídicas aqui, siga este fluxo
(complementa a skill `legislação-barra-do-choça`).

## Ferramentas (rodar a partir desta pasta)
- `python -m leis buscar "termos" [--municipio barra-do-choca | --esfera federal|estadual|municipal] [--vigentes] [--normas] [--limite N] [--json]`
- `python -m leis norma "lei 8.666/1993" [--artigo 37]` · `python -m leis norma "lei orgânica barra do choça" --artigo 10`
- `python -m leis dossie "tema" [--consulta "sinônimo"]... --formato md|docx|ambos` → grava em `saidas/`
- `python -m leis importar [arquivos]` (PDF/HTML/DOCX/TXT de Barra do Choça em `acervo/barra-do-choca/entrada/`), depois `python -m leis indexar`
- Banco: `~/leis-dados/leis.db` · Fonte: `~/leis-dados/fonte` (clone esparso de github.com/ctresb/leis) · Importados: `~/leis-dados/extra`

## App LIA (chat com interface gráfica)
- `python -m leis app` (ou `LIA.bat` / atalho "LIA" na Área de Trabalho) → http://127.0.0.1:8765 em janela de app.
  O servidor roda em segundo plano (pythonw, sem console, ~26 MB, 0% CPU ocioso) e é reaproveitado se já estiver ativo.
  `--status`, `--parar` (ou botão "Desligar LIA"), `--sem-janela`, `--primeiro-plano` (depuração no terminal),
  `--iniciar-com-windows` / `--nao-iniciar-com-windows`. Estado em `~/leis-dados/lia/servidor.json`, log em `servidor.log`.
- Código: `leis/app/` (servidor stdlib + SSE, motores `claude`/`codex`/`agy`/`ollama`/`openai_local`/`busca`, cliente local em `local_llm.py`), interface em `leis/app/static/`. Contrato: `SPEC-APP.md`.
- Conversas em `~/leis-dados/lia/conversas/`. O prompt da LIA (`motores.PROMPT_LIA`) segue o fluxo abaixo.
- Memória opcional da LIA numa nota Markdown (ex.: Obsidian): `leis/app/memoria.py` (`python -m leis memoria mostrar`; `LIA_VAULT`/`LIA_MEMORIA`).

## Fluxo de análise jurídica
1. Identifique o tema e gere 2–5 consultas (termos técnicos + sinônimos populares).
2. Busque primeiro em Barra do Choça (`--municipio barra-do-choca`), depois estadual BA, depois federal/CF.
3. Leia o artigo integral (`norma ... --artigo N`) antes de citar; nunca cite só pelo trecho.
4. Responda com: regra geral · exceções · hierarquia/competência (CF art. 30 para interesse local;
   norma municipal não contraria lei federal/estadual) · citações exatas (norma, artigo, §, inciso) com link `fonte`.
5. Se a base não tiver a norma, diga claramente ("não consta na base") e indique onde obtê-la — nunca invente.
6. Para entregar arquivo: `dossie` e depois preencha a seção "Análise jurídica" do .md/.docx gerado.
7. Avise que o texto pode estar desatualizado (situação `revogada` desconhecida em várias normas municipais).

## Cobertura atual
- Federal: Constituição, leis ordinárias, complementares, emendas, decretos-lei, MPs, leis delegadas.
- Bahia: Constituição Estadual, leis ordinárias, complementares, delegadas, emendas, decretos.
- Barra do Choça (96 normas): Lei Orgânica (consolidada c/ Emenda 001/2022), Regimento Interno da Câmara
  (Res. 002/2022), Código de Ética (Res. 003/2022), Leis 430/2022, 445/2023, 502/2025, 504/2025 e ~89 leis
  publicadas no DOEM 2017–2023 (coletor `coletar-doem`, texto via OCR — conferir com o PDF em `fonte` antes de
  citar literalmente). Acervo municipal ainda parcial — ver `FONTES-BARRA-DO-CHOCA.md`.
- Lacunas conhecidas da fonte: a Lei 14.133/2021 no repositório contém só a promulgação das partes vetadas
  (texto integral ausente); confirme sempre artigos críticos no link `fonte`.

## Atualização
- `python -m leis coletar-doem --cadernos "lei,lei complementar,lei ordinária" --curl-ssl` (incremental, respeita
  intervalo de 2 s; só doem.org.br — IO/SAI proíbe robôs) e `--reprocessar-falhas` (usa cache, sem rede).
- `git -C ~/leis-dados/fonte pull` para atualizar federal/BA; depois `python -m leis indexar`.
