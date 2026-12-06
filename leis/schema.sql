-- Esquema do banco de legislação (SQLite + FTS5).
-- Contrato compartilhado entre indexador.py, busca.py, relatorios.py e importar_municipal.py.
-- Não altere sem atualizar SPEC.md.

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS normas (
    id           INTEGER PRIMARY KEY,
    caminho      TEXT NOT NULL UNIQUE,   -- caminho relativo à raiz de origem, com '/' (ex.: federal/leis-ordinarias/1990/lei-7991-1990-01-03.md)
    raiz         TEXT NOT NULL,          -- 'fonte' (repo ctresb) ou 'extra' (importações próprias, ex.: Barra do Choça)
    esfera       TEXT NOT NULL CHECK (esfera IN ('federal','estadual','municipal')),
    uf           TEXT,                   -- 'BA' para estadual/municipal; NULL para federal
    municipio    TEXT,                   -- nome legível ('Barra do Choça'); NULL se não municipal
    municipio_slug TEXT,                 -- 'barra-do-choca'
    tipo         TEXT,                   -- valor do cabeçalho 'tipo' (ex.: 'Lei Ordinária'); 'Constituição Federal' para constituicao.md
    tipo_slug    TEXT,                   -- nome da pasta do tipo (ex.: 'leis-ordinarias', 'lei-organica', 'constituicao')
    numero       TEXT,
    ano          INTEGER,
    data         TEXT,                   -- ISO AAAA-MM-DD quando disponível
    titulo       TEXT,
    ementa       TEXT,
    revogada     INTEGER,                -- 1, 0 ou NULL (desconhecido)
    situacao     TEXT,
    fonte        TEXT,                   -- URL oficial de origem
    urn          TEXT,
    texto        TEXT NOT NULL,          -- corpo Markdown (sem o cabeçalho YAML)
    peso         REAL NOT NULL DEFAULT 1.0, -- prioridade na busca: Barra do Choça 3.0, demais municipais BA 1.5, estadual BA 2.0, federal 1.8, Constituição Federal 2.5
    sha256       TEXT NOT NULL,          -- hash do arquivo, para indexação incremental
    indexado_em  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_normas_esfera ON normas(esfera, uf, municipio_slug);
CREATE INDEX IF NOT EXISTS ix_normas_tipo   ON normas(tipo_slug, ano);
CREATE INDEX IF NOT EXISTS ix_normas_num    ON normas(numero, ano);

-- Dispositivos: um registro por artigo (com seus parágrafos/incisos), na ordem do texto.
-- Trecho antes do Art. 1º (epígrafe/preâmbulo) vira ordem 0, rotulo 'Preâmbulo'.
CREATE TABLE IF NOT EXISTS dispositivos (
    id        INTEGER PRIMARY KEY,
    norma_id  INTEGER NOT NULL REFERENCES normas(id) ON DELETE CASCADE,
    ordem     INTEGER NOT NULL,
    rotulo    TEXT NOT NULL,             -- 'Art. 5º', 'Art. 10', 'Art. 1º-A', 'Preâmbulo'
    artigo    TEXT,                      -- forma normalizada: '5', '10', '1-A'; NULL no preâmbulo
    titulo_secao TEXT,                   -- último cabeçalho de seção acima (ex.: 'CAPÍTULO I — DAS DISPOSIÇÕES GERAIS')
    texto     TEXT NOT NULL,
    UNIQUE (norma_id, ordem)
);

CREATE INDEX IF NOT EXISTS ix_disp_norma ON dispositivos(norma_id, artigo);

CREATE VIRTUAL TABLE IF NOT EXISTS normas_fts USING fts5(
    titulo, ementa, texto,
    content='normas', content_rowid='id',
    tokenize='unicode61 remove_diacritics 2'
);

CREATE VIRTUAL TABLE IF NOT EXISTS dispositivos_fts USING fts5(
    rotulo, texto,
    content='dispositivos', content_rowid='id',
    tokenize='unicode61 remove_diacritics 2'
);

-- Gatilhos mantêm o FTS em sincronia (padrão external-content do FTS5).
CREATE TRIGGER IF NOT EXISTS normas_ai AFTER INSERT ON normas BEGIN
    INSERT INTO normas_fts(rowid, titulo, ementa, texto) VALUES (new.id, new.titulo, new.ementa, new.texto);
END;
CREATE TRIGGER IF NOT EXISTS normas_ad AFTER DELETE ON normas BEGIN
    INSERT INTO normas_fts(normas_fts, rowid, titulo, ementa, texto) VALUES ('delete', old.id, old.titulo, old.ementa, old.texto);
END;
CREATE TRIGGER IF NOT EXISTS normas_au AFTER UPDATE ON normas BEGIN
    INSERT INTO normas_fts(normas_fts, rowid, titulo, ementa, texto) VALUES ('delete', old.id, old.titulo, old.ementa, old.texto);
    INSERT INTO normas_fts(rowid, titulo, ementa, texto) VALUES (new.id, new.titulo, new.ementa, new.texto);
END;
CREATE TRIGGER IF NOT EXISTS disp_ai AFTER INSERT ON dispositivos BEGIN
    INSERT INTO dispositivos_fts(rowid, rotulo, texto) VALUES (new.id, new.rotulo, new.texto);
END;
CREATE TRIGGER IF NOT EXISTS disp_ad AFTER DELETE ON dispositivos BEGIN
    INSERT INTO dispositivos_fts(dispositivos_fts, rowid, rotulo, texto) VALUES ('delete', old.id, old.rotulo, old.texto);
END;
CREATE TRIGGER IF NOT EXISTS disp_au AFTER UPDATE ON dispositivos BEGIN
    INSERT INTO dispositivos_fts(dispositivos_fts, rowid, rotulo, texto) VALUES ('delete', old.id, old.rotulo, old.texto);
    INSERT INTO dispositivos_fts(rowid, rotulo, texto) VALUES (new.id, new.rotulo, new.texto);
END;

CREATE TABLE IF NOT EXISTS meta (chave TEXT PRIMARY KEY, valor TEXT);
