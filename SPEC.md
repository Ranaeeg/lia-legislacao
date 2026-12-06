# Sistema de Legislação — Federal, Bahia e Barra do Choça

Objetivo: (1) busca por termos/contexto, (2) material para análise jurídica baseada na pesquisa,
(3) geração de resumos e arquivos. Foco: leis federais, leis da Bahia e, principalmente, leis
municipais de Barra do Choça (BA).

## Regras gerais
- Python 3.9+ (rodando 3.15), somente stdlib + `pypdf` + `python-docx` (já instalados). Sem PyYAML:
  o cabeçalho YAML é simples (`chave: valor`, strings entre aspas, datas, true/false/null) e é lido à mão.
- Testes com `unittest` (sem pytest): `python -m unittest discover -s tests -v` a partir da raiz do projeto.
- Textos de interface e mensagens em português do Brasil. Tudo UTF-8 (Windows: abrir arquivos com `encoding="utf-8"`
  e reconfigurar `sys.stdout` para utf-8 nos `main`).
- Zero alucinação: o sistema só devolve o que está na base, sempre com a citação (título, artigo, URL `fonte`).
- Caminhos vêm de `leis/config.py`. Esquema do banco: `leis/schema.sql` (contrato fixo — não alterar).
- CLI: `python -m leis <comando>`; `leis/cli.py` despacha para `main(argv: list[str]) -> int` de cada módulo.

## Dados
- `config.FONTE` = clone esparso de github.com/ctresb/leis (`constituicao.md`, `federal/...`, `estaduais/BA/...`,
  `municipais/BA/...`). Cada `.md` tem cabeçalho YAML entre `---` (exceto `constituicao.md`) e corpo Markdown.
  Campos vistos: titulo, uf, tipo, tipo_na_fonte, numero, data, ementa, revogada, situacao, versao_texto, urn,
  fonte, municipio, codigo_ibge, publicacao, baixado_em. Artigos aparecem como `**Art. 1º**`, `**Art. 10.**`,
  `**Art. 1º-A**`, às vezes sem negrito (`Art. 2º -`). Seções como `#### CAPÍTULO I — ...`.
- Pastas começadas por `_` (`_fonte`, `_indice`, `_falhas.jsonl`...) são ignoradas.
- `config.EXTRA` = normas importadas por nós, mesmo layout e mesmo formato de cabeçalho
  (`municipais/BA/barra-do-choca/<tipo-slug>/<ano>/<arquivo>.md`).
- Barra do Choça NÃO está no repositório-fonte; leis.org bloqueia acesso automatizado. Fonte a definir (pesquisa em andamento).

## Módulos e responsáveis
| Arquivo | Conteúdo |
|---|---|
| `leis/indexador.py` + `tests/test_indexador.py` | varre FONTE e EXTRA, preenche `normas` e `dispositivos` |
| `leis/busca.py` + `tests/test_busca.py` | API e CLI de busca, `norma` |
| `leis/relatorios.py` + `tests/test_relatorios.py` | dossiê/resumo em .md e .docx |
| `leis/importar_municipal.py` + `tests/test_importar.py` | converte PDF/HTML/DOCX/TXT em .md no formato da base |

### indexador.py
- `parse_markdown(texto: str) -> tuple[dict, str]`: cabeçalho e corpo.
- `dividir_dispositivos(corpo: str) -> list[dict]` com chaves `ordem, rotulo, artigo, titulo_secao, texto`.
- `classificar(caminho_rel: str, cab: dict) -> dict`: esfera/uf/municipio/municipio_slug/tipo_slug/ano/peso
  (pesos em `config.PESOS`; Barra do Choça = `municipal_foco`; `constituicao.md` → esfera federal,
  tipo 'Constituição Federal', tipo_slug 'constituicao'; `estaduais/BA/constituicao/...` → tipo 'Constituição Estadual').
  Nome do município: campo `municipio` do cabeçalho; senão, derive do slug.
- `indexar(db_path, raizes: dict[str, Path], pastas=config.PASTAS_INDEXADAS, completo=False, progresso=True) -> dict`:
  incremental por sha256 (pula inalterados, atualiza alterados, remove registros cujo arquivo sumiu),
  transações em lote (ex.: 2000 arquivos), `PRAGMA journal_mode=WAL`, `synchronous=NORMAL`. Ao final grava em `meta`
  data/contagens e roda `INSERT INTO normas_fts(normas_fts) VALUES('optimize')`. Retorna estatísticas.
  `revogada`: true→1, false→0, null/ausente→NULL. Arquivo ilegível → registra aviso e segue.
- CLI `indexar [--completo] [--db CAMINHO] [--fonte DIR] [--extra DIR]`.

### busca.py
- `conectar(db_path=None) -> sqlite3.Connection` (row_factory=sqlite3.Row).
- `montar_consulta_fts(texto: str, modo='e'|'ou') -> str`: aceita frases entre aspas, prefixo `termo*`,
  remove stopwords do português em texto livre, escapa caracteres especiais do FTS5.
- `buscar(con, consulta, *, esfera=None, uf=None, municipio=None, tipo=None, ano_de=None, ano_ate=None,
  vigentes=False, nivel='dispositivo'|'norma', limite=20) -> list[dict]`: ranking = bm25 ajustado por `normas.peso`
  (Barra do Choça primeiro em empate de relevância); se o modo 'e' não achar nada, repete em 'ou'. Cada resultado traz
  norma_id, titulo, esfera, municipio, tipo, numero, ano, data, ementa, fonte, revogada, rotulo/artigo (nível dispositivo),
  trecho com o termo destacado (`snippet`, marcadores `[[ ]]`), pontuacao.
- `contexto(con, dispositivo_id, vizinhos=1) -> list[dict]`: o artigo e os vizinhos.
- `obter_norma(con, ref) -> dict|None`: ref = id numérico, ou texto como "lei 8.666/1993", "LC 101/2000",
  "lei municipal 123/2019 barra do choça", "constituição art. 37".
- `artigo(con, norma_id, artigo: str) -> dict|None`.
- CLI `buscar "termos" [--esfera federal|estadual|municipal] [--municipio barra-do-choca] [--tipo leis-ordinarias]
  [--de ANO] [--ate ANO] [--vigentes] [--normas] [--limite N] [--json]` e `norma REF [--artigo N] [--json]`.

### relatorios.py
- `dossie(con, tema: str, consultas: list[str]|None=None, limite_por_esfera=15) -> dict`: agrupa resultados por esfera
  na ordem Municipal (Barra do Choça) → Estadual (BA) → Federal (inclui Constituição), com ementa, artigos relevantes
  (texto integral do artigo) e link da fonte; inclui seção "Lacunas" listando esferas sem resultado.
- `ficha_norma(con, norma_id) -> dict`: dados, ementa, sumário de artigos (rótulos e primeira frase), situação.
- `exportar_md(dados, caminho)` e `exportar_docx(dados, caminho)` (python-docx; títulos, tabelas, citações).
- Nome de arquivo: `saidas/AAAA-MM-DD_<slug-do-tema>.md|.docx`.
- Seção final "Análise jurídica" fica com marcador para ser preenchida pelo assistente (Claude), não gerada aqui.
- CLI `dossie "tema" [--consulta "..."]... [--formato md|docx|ambos] [--saida DIR]` e `dossie --norma REF`.

### importar_municipal.py
- Entrada: arquivos em `config.ENTRADA_MUNICIPAL` (ou caminho dado). Extrai texto (pypdf para PDF; html.parser
  para HTML; python-docx para DOCX; TXT direto). PDF sem texto (escaneado) → registra em relatório "precisa de OCR".
- Detecta na epígrafe tipo (Lei Ordinária, Lei Complementar, Decreto, Lei Orgânica, Emenda à Lei Orgânica,
  Resolução, Portaria, Decreto Legislativo), número, data (por extenso ou dd/mm/aaaa) e ementa.
- Normaliza artigos para `**Art. Nº**` e escreve `.md` com cabeçalho no formato da base:
  titulo, tipo, numero, data, ementa, municipio "Barra do Choça", uf "BA", codigo_ibge, fonte (URL ou
  "arquivo local: <nome>"), baixado_em, revogada null, versao_texto "importado de <formato>".
- Saída: `config.EXTRA/municipais/BA/barra-do-choca/<tipo-slug>/<ano>/<tipo-slug>-<numero>-<ano>.md`.
  Não sobrescreve arquivo idêntico; se diferente, grava e avisa.
- CLI `importar [ARQUIVOS_OU_PASTA...] [--fonte-url URL] [--dry-run]`; imprime resumo.

## Análise jurídica
Feita pelo assistente (skill `legislação-barra-do-choça`) sobre a saída de `buscar`/`dossie`:
regra geral, exceções, hierarquia (CF > federal > estadual > municipal, competência do art. 30 CF),
citações exatas e link da fonte. Nunca citar o que não está na base.
