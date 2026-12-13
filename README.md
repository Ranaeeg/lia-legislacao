<div align="center">

<img src="leis/app/static/lia.svg" alt="Lia, a corujinha" width="140">

# LIA — Legislação com Inteligência Artificial

**Pesquisa jurídica local sobre a legislação federal, da Bahia e de Barra do Choça (BA), com respostas citadas artigo por artigo.**

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![SQLite FTS5](https://img.shields.io/badge/SQLite-FTS5-003B57?logo=sqlite&logoColor=white)
[![Testes](https://github.com/Ranaeeg/lia-legislacao/actions/workflows/testes.yml/badge.svg)](https://github.com/Ranaeeg/lia-legislacao/actions/workflows/testes.yml)
![Dependências](https://img.shields.io/badge/depend%C3%AAncias-2-1E5AA8)
![Licença](https://img.shields.io/badge/licen%C3%A7a-MIT-123A70)
![Plataforma](https://img.shields.io/badge/roda-100%25%20local-C8962E)

[Visão geral](#visão-geral) · [Telas](#telas) · [Recursos](#recursos) · [Instalação](#instalação) · [Uso](#uso) · [Arquitetura](#arquitetura) · [Fontes](#fontes-dos-dados) · [Aviso legal](#aviso-legal)

</div>

---

## Visão geral

A **LIA** é um assistente de pesquisa jurídica que roda inteiramente no seu computador. Ela indexa **mais de 76 mil normas** —
Constituição Federal, leis federais, legislação da Bahia e o acervo municipal de **Barra do Choça (BA)** — num banco SQLite com
busca de texto completo, e oferece:

- uma **interface de chat** no padrão visual **Kronos Assessoria** (a corujinha Lia 🦉 em paleta mármore, azul Egeu e areia dourada, com tema claro e escuro e fontes locais `.woff2` `Manrope`, `Marcellus` e `Cinzel` em `leis/app/static/fonts/`, sem CDN externa) que responde perguntas jurídicas citando norma, artigo e fonte oficial;
- uma **linha de comando** para busca, leitura de artigos e geração de **dossiês em Word e Markdown**;
- **coletores e importadores** que trazem leis municipais publicadas em diário oficial, inclusive PDFs digitalizados (com OCR).

O princípio do projeto é **zero alucinação**: o sistema só devolve o que está na base, sempre com a citação exata e o link da fonte.
Quando uma norma não está disponível, a resposta diz claramente *"não consta na base"* e indica onde obtê-la.

| Esfera | Normas indexadas |
|---|---:|
| Federal (Constituição, leis, LCs, emendas, decretos-lei, MPs) | 37.105 |
| Estadual — Bahia (Constituição Estadual, leis, decretos) | 38.943 |
| Municipal — Barra do Choça (Lei Orgânica, Regimento, ~90 leis) | 96 |
| **Total** | **76.574** |

## Telas

<table>
<tr>
<td width="50%"><img src="docs/prints/01-inicio.png" alt="Tela inicial da LIA"><br><sub><b>Tela inicial</b> — sugestões de pergunta, atalhos e o tamanho da base em tempo real.</sub></td>
<td width="50%"><img src="docs/prints/02-conversa-claude.png" alt="Resposta jurídica citada"><br><sub><b>Análise jurídica</b> — regra municipal, comparação com a Lei 8.112/1990, requisitos e avisos sobre a fonte.</sub></td>
</tr>
<tr>
<td width="50%"><img src="docs/prints/03-citacao-painel-norma.png" alt="Painel da norma"><br><sub><b>Citações clicáveis</b> — cada citação abre a norma original no painel lateral, com metadados e link da fonte.</sub></td>
<td width="50%"><img src="docs/prints/04-busca.png" alt="Busca na base"><br><sub><b>Busca direta</b> — pesquisa por esfera, município e vigência, com o termo destacado no trecho.</sub></td>
</tr>
<tr>
<td width="50%"><img src="docs/prints/05-tema-escuro.png" alt="Tema escuro"><br><sub><b>Tema escuro</b> — segue o sistema ou é escolhido pelo usuário.</sub></td>
<td width="50%" align="center"><img src="docs/prints/06-celular.png" alt="Versão para celular" width="260"><br><sub><b>Responsivo</b> — histórico e painel viram gavetas em telas pequenas.</sub></td>
</tr>
</table>

## Recursos

**Chat jurídico (app LIA)**
- Seis motores: **Claude**, **Codex** e **Antigravity (`agy`)** (análise completa via CLI), **Ollama (local)** e **Servidor local (LM Studio / llama.cpp)** (IA local via HTTP) e **Busca direta (sem IA)** (sempre disponível), com seleção opcional de modelo quando suportado.
- O agente segue um fluxo fixo: busca em Barra do Choça → Bahia → federal, lê o **artigo integral** antes de citar e
  estrutura a resposta em regra geral, exceções e hierarquia/competência (CF, art. 30).
- **Busca direta** entrega trechos por esfera **e o texto integral do dispositivo mais relevante de cada uma**,
  sem depender de nenhum modelo de linguagem.
- Respostas em *streaming* (SSE), com as etapas da consulta visíveis e possibilidade de cancelar.
- Citações no formato `norma://id?artigo=N` abrem a norma no painel lateral, já rolada até o artigo.
- Histórico de conversas com data/hora, renomear/excluir, geração de dossiê a partir de uma resposta e
  **exportação da conversa inteira em Markdown** (ícone de download no cabeçalho).
- No painel **Norma**: filtrar os artigos por termo, **ir direto ao artigo** por número, aviso de quantos
  resultados a busca interna encontrou e **geração da ficha da norma em Word** (dados, ementa e sumário de todos os artigos).
- Memória opcional em uma nota Markdown (ex.: Obsidian) com preferências e lições aprendidas — com filtro que recusa CPF, CNPJ, e-mails e credenciais.
- Servidor leve em segundo plano (~26 MB, 0% de CPU ocioso), janela em modo aplicativo, atalho na Área de Trabalho e desligamento automático ao fechar a janela.

**Motor de busca**
- SQLite **FTS5** com ranking BM25 ajustado por peso da esfera (a legislação municipal de foco aparece primeiro em empate).
- Frases entre aspas, prefixos (`licen*`), remoção de *stopwords* e fallback automático de "todos os termos" para "qualquer termo".
- Resolução de referências em linguagem natural: `"lei 8.112/1990"`, `"LC 101/2000"`, `"constituição art. 37"`, `"lei orgânica barra do choça"`.
- Indexação incremental por SHA-256 (só reprocessa o que mudou).

**Acervo municipal**
- Importador de **PDF, HTML, DOCX e TXT** que detecta tipo, número, data e ementa e normaliza os artigos.
- Coletor do diário oficial **DOEM** (incremental, com intervalo de 2 s entre requisições e cache local).
- **OCR** de PDFs digitalizados com o motor pt-BR nativo do Windows.

**Dossiês**
- Relatórios em **.docx** e **.md** agrupados por esfera, com o texto integral dos artigos relevantes, links das fontes e
  uma seção de lacunas — prontos para receber a análise jurídica.

## Instalação

Requisitos: **Python 3.10+** (desenvolvido em 3.15; testado no CI em 3.10 e 3.13, Ubuntu e Windows) e Git.
O app funciona em qualquer sistema; atalhos, início automático e OCR são específicos do Windows.

```bash
git clone https://github.com/Ranaeeg/lia-legislacao.git
cd lia-legislacao
pip install -r requirements.txt
```

**Montar a base de dados** (o banco não acompanha o repositório):

```bash
# 1. Legislação federal e da Bahia: clone esparso do repositório público ctresb/leis
git clone --filter=blob:none --sparse https://github.com/ctresb/leis ~/leis-dados/fonte
git -C ~/leis-dados/fonte sparse-checkout set constituicao.md federal estaduais/BA municipais/BA

# 2. Acervo municipal incluído no repositório (Lei Orgânica, Regimento, Código de Ética, leis)
python -m leis importar

# 3. (Opcional) leis publicadas no diário oficial municipal
python -m leis coletar-doem --cadernos "lei,lei complementar,lei ordinária"

# 4. Indexar tudo em ~/leis-dados/leis.db
python -m leis indexar
```

> A pasta de dados pode ser trocada com a variável `LEIS_DADOS` (e o banco com `LEIS_DB`).

## Uso

### App com interface gráfica

```bash
python -m leis app            # abre http://127.0.0.1:8765 em janela de aplicativo
python -m leis app --status   # informa se o servidor está rodando
python -m leis app --parar    # desliga o servidor em segundo plano
python -m leis app --atalho   # cria o atalho "LIA" na Área de Trabalho (Windows)
```

Aberta pelo atalho (ou `python -m leis app`), a LIA **desliga sozinha ~3 min depois de a janela ser fechada**
(nunca no meio de uma resposta; ajuste com `LIA_OCIOSO_MIN`, `0` desativa). `--sem-janela` e `--iniciar-com-windows`
mantêm o servidor ativo até `--parar`; o recomendado é abrir sob demanda.

No Windows, basta dar dois cliques em `LIA.bat`. Os motores são habilitados automaticamente conforme a disponibilidade local:
**Claude** ([`claude`](https://docs.claude.com/en/docs/claude-code)), **Codex** (`codex`) e **Antigravity (`agy`)** quando seus CLIs estão instalados;
**Ollama (local)** (`LIA_OLLAMA_URL`, padrão `http://127.0.0.1:11434`, iniciado sob demanda quando instalado com modelos) e
**Servidor local (LM Studio / llama.cpp)** (`LIA_OPENAI_LOCAL_URL`, padrão `http://127.0.0.1:1234/v1`); e a **Busca direta (sem IA)**, que funciona sem nenhum deles.
Quando suportado pelo motor (como **Ollama** e **Servidor local** na interface, além do parâmetro opcional de modelo em `agy`), é possível selecionar o modelo desejado.

### Linha de comando

```bash
# Buscar (Barra do Choça primeiro), filtrando por esfera ou município
python -m leis buscar "licença para tratar de interesses particulares" --municipio barra-do-choca
python -m leis buscar "regularização fundiária" --esfera estadual --vigentes --limite 10

# Ler uma norma ou um artigo específico
python -m leis norma "lei 8.112/1990" --artigo 91
python -m leis norma "lei orgânica barra do choça" --artigo 10

# Gerar dossiê em Word e Markdown (grava em saidas/)
python -m leis dossie "regularização fundiária" --consulta "Reurb" --formato ambos
```

Todos os comandos aceitam `--json` para integração com outras ferramentas.

## Arquitetura

```mermaid
flowchart LR
    subgraph Fontes
        A[ctresb/leis<br/>federal + BA]
        B[DOEM<br/>diário oficial]
        C[PDF / HTML / DOCX<br/>acervo local]
    end
    B -->|coletor_doem + OCR| E
    C -->|importar_municipal| E[Markdown<br/>normalizado]
    A --> I
    E --> I[indexador]
    I --> D[(SQLite + FTS5<br/>normas · dispositivos)]
    D --> S[busca]
    S --> R[relatorios<br/>.docx / .md]
    S --> CLI[CLI<br/>python -m leis]
    S --> APP[servidor LIA<br/>HTTP + SSE]
    APP --> M{motores}
    M --> M1["Claude"]
    M --> M2["Codex"]
    M --> M3["Antigravity (agy)"]
    M --> M4["Ollama (local)"]
    M --> M5["Servidor local (LM Studio / llama.cpp)"]
    M --> M6["Busca direta (sem IA)"]
    APP --> UI[Interface web<br/>HTML/CSS/JS sem CDN]
```

```
leis/
├── indexador.py          # varre as fontes e preenche normas/dispositivos
├── busca.py              # FTS5, ranking, resolução de referências, CLI buscar/norma
├── relatorios.py         # dossiês e fichas em .docx/.md
├── importar_municipal.py # PDF/HTML/DOCX/TXT → Markdown no formato da base
├── coletor_doem.py       # coleta incremental do diário oficial municipal
├── ocr.py                # OCR pt-BR (Windows)
├── schema.sql            # esquema do banco
└── app/
    ├── servidor.py       # HTTP stdlib + SSE, ciclo de vida do processo
    ├── motores.py        # Claude / Codex / Antigravity / motores locais / Busca e o prompt da LIA
    ├── local_llm.py      # cliente HTTP para Ollama e servidor local (LM Studio / llama.cpp)
    ├── conversas.py      # persistência das conversas em JSON
    ├── memoria.py        # memória opcional em nota Markdown
    └── static/           # interface padrão Kronos Assessoria (sem frameworks, sem CDN)
        └── fonts/        # Manrope, Marcellus e Cinzel locais (.woff2)
tests/                    # 116 testes unittest com fixtures reais
```

Decisões de projeto:
- **Só biblioteca padrão + 2 dependências** (`pypdf`, `python-docx`): fácil de instalar em máquinas da administração pública.
- **Tudo local**: os dados não saem da máquina; a interface não carrega nada de CDN.
- **Contratos explícitos** em [`SPEC.md`](SPEC.md) (núcleo) e [`SPEC-APP.md`](SPEC-APP.md) (app e API).

### Testes

```bash
python -m unittest discover -s tests -v
```

## Fontes dos dados

- **Federal e Bahia:** repositório público [ctresb/leis](https://github.com/ctresb/leis), com links para as fontes oficiais (normas.leg.br, LegislaBahia).
- **Barra do Choça:** Câmara Municipal, Portal da Transparência e Diário Oficial (DOEM). Detalhes, prioridades e lacunas em
  [`FONTES-BARRA-DO-CHOCA.md`](FONTES-BARRA-DO-CHOCA.md). A coleta respeita os termos de uso e o `robots.txt` de cada site.

Textos de lei e atos oficiais não são protegidos por direito autoral (Lei 9.610/1998, art. 8º, IV).

## Aviso legal

A LIA é uma **ferramenta de apoio à pesquisa** e não substitui a consulta a um profissional do Direito nem o texto oficial publicado.

- A situação de vigência (revogada/alterada) de várias normas municipais é desconhecida na base.
- Leis coletadas por **OCR** podem conter erros de transcrição — confira o PDF original antes de citar literalmente.
- O acervo municipal ainda é parcial (ex.: Estatuto do Servidor e Código Tributário pendentes).

Sempre confirme artigos críticos no link `fonte` indicado em cada citação.

## Licença

Código sob a licença [MIT](LICENSE).
