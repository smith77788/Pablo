-- schema_v590: Парсер материалов (services/doclab).
-- Проект извлечения: версии схемы, материалы с версиями, строки результата и
-- сведённые записи. Владелец хранится в dl_projects.owner_id, остальные таблицы
-- скоупятся через проект. Идемпотентно.

CREATE TABLE IF NOT EXISTS dl_projects (
    id          BIGSERIAL PRIMARY KEY,
    owner_id    BIGINT NOT NULL,
    title       TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'active')),
    schema_id   BIGINT,              -- действующая версия схемы
    families    JSONB NOT NULL DEFAULT '{}'::jsonb,   -- материал → от кого переписан
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_dl_projects_owner ON dl_projects(owner_id, updated_at DESC);

-- Версия схемы неизменна: правка — новая строка.
CREATE TABLE IF NOT EXISTS dl_schemas (
    id          BIGSERIAL PRIMARY KEY,
    project_id  BIGINT NOT NULL REFERENCES dl_projects(id) ON DELETE CASCADE,
    body        JSONB NOT NULL,      -- {goal, fields, links, checks}
    chain       JSONB NOT NULL,      -- блоки рабочего места
    digest      TEXT NOT NULL,
    reason      TEXT NOT NULL DEFAULT '',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_dl_schemas_project ON dl_schemas(project_id, id DESC);

CREATE TABLE IF NOT EXISTS dl_materials (
    id          BIGSERIAL PRIMARY KEY,
    project_id  BIGINT NOT NULL REFERENCES dl_projects(id) ON DELETE CASCADE,
    title       TEXT NOT NULL,
    origin      TEXT NOT NULL CHECK (origin IN ('own', 'given', 'public')),
    answers     JSONB NOT NULL DEFAULT '{}'::jsonb,   -- ответы владельца на вопросы к этому источнику
    revoked_at  TIMESTAMPTZ,         -- разрешение отозвано: содержимое и выводы удалены
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_dl_materials_project ON dl_materials(project_id, id);

CREATE TABLE IF NOT EXISTS dl_versions (
    id           BIGSERIAL PRIMARY KEY,
    material_id  BIGINT NOT NULL REFERENCES dl_materials(id) ON DELETE CASCADE,
    n            INTEGER NOT NULL,
    file_name    TEXT NOT NULL DEFAULT '',
    file_digest  TEXT NOT NULL,
    layer_digest TEXT NOT NULL,
    layer        JSONB NOT NULL,
    rows         INTEGER NOT NULL DEFAULT 0,          -- строк в слое: предел проекта
    bytes        INTEGER NOT NULL DEFAULT 0,          -- размер слоя: предел владельца
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (material_id, n)
);

-- Результат версии материала. `stamp` — от чего он посчитан (схема + ответы):
-- не совпал с нужным — пересчитать. Поэтому прерванная обработка продолжается
-- сама, отдельного признака «в работе» нет.
CREATE TABLE IF NOT EXISTS dl_results (
    version_id  BIGINT PRIMARY KEY REFERENCES dl_versions(id) ON DELETE CASCADE,
    stamp       TEXT NOT NULL,
    meta        JSONB NOT NULL DEFAULT '{}'::jsonb,   -- раскладка, вопросы, потери, отчёт блоков
    error       TEXT NOT NULL DEFAULT '',
    made_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS dl_rows (
    version_id  BIGINT NOT NULL REFERENCES dl_versions(id) ON DELETE CASCADE,
    i           INTEGER NOT NULL,
    key         TEXT NOT NULL DEFAULT '',             -- пусто: запись не с чем сопоставить
    h           TEXT NOT NULL,                        -- отпечаток значений строки
    body        JSONB NOT NULL,
    PRIMARY KEY (version_id, i)
);
CREATE INDEX IF NOT EXISTS idx_dl_rows_key ON dl_rows(version_id, key);

-- Сведённая запись. `dep` — отпечаток всего, от чего она зависит: пересчитываются
-- только те, у кого он изменился.
CREATE TABLE IF NOT EXISTS dl_entities (
    project_id  BIGINT NOT NULL REFERENCES dl_projects(id) ON DELETE CASCADE,
    key         TEXT NOT NULL,
    dep         TEXT NOT NULL,
    body        JSONB NOT NULL,
    open        INTEGER NOT NULL DEFAULT 0,           -- нерешённых расхождений
    materials   BIGINT[] NOT NULL DEFAULT '{}',
    changed_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, key)
);

CREATE TABLE IF NOT EXISTS dl_entity_log (
    id          BIGSERIAL PRIMARY KEY,
    project_id  BIGINT NOT NULL REFERENCES dl_projects(id) ON DELETE CASCADE,
    key         TEXT NOT NULL,
    body        JSONB NOT NULL,                       -- каким было до изменения
    materials   BIGINT[] NOT NULL DEFAULT '{}',
    schema_id   BIGINT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_dl_entity_log ON dl_entity_log(project_id, key, id DESC);
