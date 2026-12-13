# LIA — Legislação com Inteligência Artificial (app local com interface gráfica)

Chat-bot local sobre a base `leis` (federal, Bahia, Barra do Choça). Mascote: **Lia, uma corujinha** com paleta de
café (Barra do Choça é terra do café): marrom café `#4A2C1D`, creme `#F3E9DC`, caramelo `#C08552`, verde folha
`#5B7F4A`, dourado `#E0A526`. Interface em português do Brasil. Roda 100% local: servidor Python stdlib
(`http.server.ThreadingHTTPServer`) + página HTML/CSS/JS sem CDN, sem dependências novas.

Iniciar: `python -m leis app [--porta 8765] [--host 127.0.0.1] [--sem-navegador]` → abre o navegador em modo
aplicativo (Edge/Chrome `--app=http://127.0.0.1:8765`; senão `webbrowser.open`). `LIA.bat` na raiz faz o mesmo.
`python -m leis app --atalho` cria atalho "LIA" na Área de Trabalho (PowerShell WScript.Shell, ícone `leis/app/static/lia.ico`).

Ciclo de vida: o modo padrão/atalho inicia `pythonw -m leis app --servir --ocioso-min N` (sem janela) e o servidor
**desliga sozinho** (mesmo caminho de `/api/desligar`) após `LIA_OCIOSO_MIN` minutos (padrão 3; `0` desativa) sem
presença nem requisições **e** sem chat/motor em andamento. `--primeiro-plano`, `--sem-navegador`, `--sem-janela` e
`--iniciar-com-windows` não têm ociosidade (os dois últimos ficam ativos até `--parar`; o recomendado é abrir sob demanda).
Toda chamada a `subprocess` no pacote passa `creationflags=leis.processos.SEM_JANELA` (CREATE_NO_WINDOW; 0 fora do
Windows) — garantido por `tests/test_processos.py` (AST).

## Arquivos
| Arquivo | Dono |
|---|---|
| `leis/app/__init__.py`, `leis/app/servidor.py`, `leis/app/motores.py`, `leis/app/local_llm.py`, `leis/app/conversas.py`, `tests/test_app.py`, `tests/test_agentes_novos.py`, `LIA.bat` | backend |
| `leis/app/static/index.html`, `app.css`, `app.js`, `lia.svg`, `lia.ico`, `favicon.svg` | frontend |
`leis/cli.py` ganha `"app": ("leis.app.servidor", "main")` (backend faz).

## API (JSON UTF-8; erros → `{"erro": "mensagem"}` com status 4xx/5xx)
- `GET /` e `GET /static/<arquivo>` → arquivos de `leis/app/static/` (sem path traversal).
- `GET /api/status` → `{"nome":"LIA","versao":"1.1.0","base":{"total":N,"federal":N,"estadual":N,"municipal":N,"barra_do_choca":N,"atualizado_em":"..."},"motores":[{"id":"claude","nome":"Claude (análise completa)","grupo":"nuvem","disponivel":true,"detalhe":"..."},{"id":"codex",...},{"id":"agy",...},{"id":"ollama","nome":"Ollama (local)","grupo":"local","disponivel":true,"selecionar_modelo":true,"modelos":[...],"modelo_padrao":"..."},{"id":"openai_local",...},{"id":"busca","nome":"Busca direta (sem IA)","grupo":"sem_ia","disponivel":true}]}`
- `POST /api/buscar` `{"consulta":str,"esfera"?:str,"municipio"?:str,"vigentes"?:bool,"nivel"?:"dispositivo"|"norma","limite"?:int}` → `{"resultados":[...]}` (campos de `leis.busca.buscar`: norma_id, titulo, esfera, municipio, tipo, numero, ano, ementa, fonte, rotulo, artigo, trecho com `[[ ]]`, pontuacao).
- `GET /api/norma?id=N` → `{"norma":{id,titulo,esfera,municipio,tipo,numero,ano,data,ementa,fonte,revogada,situacao},"dispositivos":[{"ordem","rotulo","artigo","titulo_secao","texto"}]}`. `&artigo=X` → só aquele artigo em `dispositivos`. `GET /api/norma?ref=lei%208.112/1990` também aceito (`obter_norma`).
- `POST /api/dossie` `{"tema":str,"consultas"?:[str],"formato":"md"|"docx"|"ambos"}` → `{"arquivos":[{"nome":"2026-12-06_tema.md","url":"/api/arquivo/2026-12-06_tema.md"}]}`.
- `POST /api/ficha` `{"ref":str,"formato":"md"|"docx"|"ambos"}` → ficha (`relatorios.ficha_norma`) de uma norma por id ou referência (`"lei orgânica barra do choça"`, `"1"`, etc.); 404 se não constar.
- `GET /api/arquivo/<nome>` → baixa de `saidas/` (só nomes simples, sem `/`/`..`).
- `GET /api/conversas` → `[{"id","titulo","atualizada_em","motor"}]` (mais recente primeiro).
- `GET /api/conversas/<id>` → `{"id","titulo","motor","modelo"?:str,"criada_em","atualizada_em","mensagens":[{"papel":"usuario"|"lia","texto","em","etapas"?:[str]}]}`.
- `DELETE /api/conversas/<id>`; `PATCH /api/conversas/<id>` `{"titulo"}`.
- `GET /api/conversas/<id>/exportar` → a conversa inteira em `text/markdown` como download (`Content-Disposition: attachment`), com as mensagens e as etapas.
- `POST /api/chat` `{"conversa_id"?:str,"mensagem":str,"motor":"claude"|"codex"|"agy"|"ollama"|"openai_local"|"busca","modelo"?:str}` → **SSE** (`text/event-stream`), eventos `event: <tipo>\ndata: <json>\n\n`:
  - `inicio` `{"conversa_id","titulo"}`
  - `etapa` `{"texto":"Buscando “licença servidor” em Barra do Choça…"}` (cada uso de ferramenta do agente, legível)
  - `texto` `{"delta":"..."}` (streaming do texto da resposta; se o motor não fizer streaming, um único delta)
  - `fim` `{"texto":"resposta completa","arquivos":[{"nome","url"}]}` (arquivos de `saidas/` criados durante a resposta)
  - `erro` `{"mensagem"}`
- `POST /api/chat/cancelar` `{"conversa_id"}` → mata o processo do agente.
- `POST /api/presenca` (sem corpo) → `{"ok":true}`. O frontend envia a cada 30 s e via `navigator.sendBeacon` no
  `pagehide`; qualquer requisição também conta como atividade.

## Links especiais no texto das respostas (o frontend trata)
- `[Lei 8.112/1990, art. 91](norma://123?artigo=91)` → abre a norma id 123 no painel lateral, rolando ao artigo.
- `[dossiê](/api/arquivo/nome.docx)` → download. Links http(s) abrem em nova aba.

## Motores (`leis/app/motores.py` e `leis/app/local_llm.py`)
- **claude**: `claude -p <mensagem> --output-format stream-json --verbose --include-partial-messages
  --append-system-prompt <PROMPT_LIA> --allowedTools "Bash(python -m leis:*)" Read Glob Grep` com `cwd` = raiz do
  projeto; `--resume <session_id>` nas mensagens seguintes (session_id salvo na conversa). Converte o stream-json
  em eventos SSE (tool_use Bash → `etapa` legível; deltas de texto → `texto`). Detecta disponibilidade via `shutil.which`.
- **codex**: `codex exec --json` (ver `codex exec --help`) com sandbox read-only + prompt equivalente; `codex exec resume`
  se suportado, senão reenvia histórico resumido. Mesmo mapeamento para SSE.
- **agy**: `agy --output-format stream-json --mode accept-edits --disable-slash-commands --add-dir <projeto> --settings <permissoes>`
  com prompt em `--print=<prompt>` (limitado a 28.000 unidades UTF-16 no Windows) e retomada via `--conversation <id>`.
- **ollama**: cliente HTTP stdlib (`LIA_OLLAMA_URL`, padrão `http://127.0.0.1:11434`) com descoberta de modelos por
  `/api/tags` ou manifests em disco (sem embeddings), auto-start sob demanda em loopback (`ollama serve`), segundo
  seletor `#modelo` na interface, ferramentas em processo (`buscar_leis`, `obter_norma`, `gerar_dossie`), ocultação de
  raciocínio (`thinking`/`<think>`) e fallback RAG automático quando o modelo não suporta `tools` (HTTP 400/422).
- **openai_local**: servidor local OpenAI-compatível (`LIA_OPENAI_LOCAL_URL`, padrão `http://127.0.0.1:1234/v1`;
  `LIA_OPENAI_LOCAL_KEY` e `LIA_OPENAI_LOCAL_MODEL` opcionais), com o mesmo loop de ferramentas e fallback RAG.
- **busca**: sem IA. Roda `buscar` em Barra do Choça, BA e federal e monta resposta em Markdown com as melhores
  ocorrências, trechos e links `norma://`. Sempre disponível.
- PROMPT_LIA: "Você é a LIA, assistente jurídica de Barra do Choça (BA)…", segue o fluxo do `CLAUDE.md` (buscar em
  Barra do Choça → BA → federal; ler o artigo integral com `python -m leis norma ... --json` antes de citar; regra geral,
  exceções, hierarquia/competência, citações exatas com links `norma://<id>?artigo=N` e link `fonte`; nunca inventar —
  "não consta na base"; para pedidos de arquivo/resumo usar `python -m leis dossie ... --formato ambos` e devolver o
  link `/api/arquivo/<nome>`; avisar sobre OCR nas leis do DOEM). Respostas em Markdown, tom acolhedor e direto.

## Conversas
JSON em `~/leis-dados/lia/conversas/<id>.json` (`config.DADOS`). Título = primeiras palavras da 1ª mensagem.

## Memória no Obsidian (`leis/app/memoria.py`)
Nota `config.MEMORIA_LIA` (caminho definido por `LIA_VAULT`/`LIA_MEMORIA`;
sem vault → `~/leis-dados/lia/memoria.md`). Seções `## Preferências`, `## Contexto do usuário`,
`## Lições e correções`, `## Temas recorrentes`, `## Histórico de uso`; itens = linhas `- `.
- Prompt: `memoria.para_prompt()` é anexado a `PROMPT_LIA` (claude: `--append-system-prompt`; codex: no prompt, e junto da
  mensagem em `exec resume`). Máx. 6000 caracteres; do histórico, só as 5 últimas linhas.
- Aprendizado: o agente encerra a resposta com `<!--lia:memoria preferencia|contexto|licao|tema: texto-->` (máx. 3).
  O servidor remove os marcadores do texto (`fim` e conversa salva) e grava os itens sem duplicar (máx. 40 por seção,
  descarta os mais antigos); recusa CPF/CNPJ/e-mail/credenciais. O frontend oculta marcadores durante o streaming.
- Uso: cada conversa nova acrescenta `AAAA-MM-DD HH:MM · motor · título` ao histórico (últimas 30). Falha de escrita só gera log.
- CLI: `python -m leis memoria caminho|mostrar|registrar <secao> "texto"`.
