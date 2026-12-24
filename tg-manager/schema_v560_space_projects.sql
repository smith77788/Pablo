-- schema_v560: проекты пространств (services/spacelab).
-- Проект сообщества или рабочего пространства с версиями, ветками и фактами.
-- Версия неизменна: правка всегда создаёт новую строку, ветка — указатель на
-- последнюю. Каждая таблица, кроме sp_projects, скоупится через проект, а
-- владелец хранится в sp_projects.owner_id. Идемпотентно.

CREATE TABLE IF NOT EXISTS sp_projects (
    id             BIGSERIAL PRIMARY KEY,
    owner_id       BIGINT NOT NULL,
    kind           TEXT NOT NULL CHECK (kind IN ('community', 'workbench')),
    title          TEXT NOT NULL DEFAULT '',
    status         TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived')),
    -- Связь с Конструктором сообществ и точка последней синхронизации: от неё
    -- считается, что изменили в проекте, а что — в сообществе мимо проекта.
    community_id   BIGINT REFERENCES cb_communities(id) ON DELETE SET NULL,
    synced_version BIGINT,
    synced_config  JSONB,
    synced_at      TIMESTAMPTZ,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_sp_projects_owner ON sp_projects(owner_id, status, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_sp_projects_community ON sp_projects(community_id) WHERE community_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS sp_versions (
    id           BIGSERIAL PRIMARY KEY,
    project_id   BIGINT NOT NULL REFERENCES sp_projects(id) ON DELETE CASCADE,
    parent_id    BIGINT,
    merged_id    BIGINT,          -- вторая родительская версия у слияния
    model        JSONB NOT NULL,
    digest       TEXT NOT NULL,
    source       TEXT NOT NULL,   -- owner | intent | ai | advisor | merge | pull | undo | restore | import
    reason       TEXT NOT NULL DEFAULT '',
    changes      JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_sp_versions_project ON sp_versions(project_id, id DESC);

CREATE TABLE IF NOT EXISTS sp_branches (
    project_id   BIGINT NOT NULL REFERENCES sp_projects(id) ON DELETE CASCADE,
    name         TEXT NOT NULL,
    head_id      BIGINT NOT NULL REFERENCES sp_versions(id) ON DELETE CASCADE,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, name)
);
CREATE INDEX IF NOT EXISTS idx_sp_branches_head ON sp_branches(head_id);

CREATE TABLE IF NOT EXISTS sp_facts (
    project_id   BIGINT NOT NULL REFERENCES sp_projects(id) ON DELETE CASCADE,
    key          TEXT NOT NULL,
    value        TEXT NOT NULL,
    source       TEXT NOT NULL CHECK (source IN ('owner', 'document', 'url', 'guess', 'ai')),
    ref          TEXT NOT NULL DEFAULT '',
    valid_days   INTEGER NOT NULL DEFAULT 0,
    checked_on   DATE NOT NULL DEFAULT CURRENT_DATE,
    revision     INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (project_id, key)
);

-- История фактов: что было раньше, откуда взято и когда.
CREATE TABLE IF NOT EXISTS sp_fact_log (
    id           BIGSERIAL PRIMARY KEY,
    project_id   BIGINT NOT NULL REFERENCES sp_projects(id) ON DELETE CASCADE,
    key          TEXT NOT NULL,
    action       TEXT NOT NULL CHECK (action IN ('set', 'confirm', 'delete')),
    value        TEXT NOT NULL DEFAULT '',
    source       TEXT NOT NULL DEFAULT '',
    ref          TEXT NOT NULL DEFAULT '',
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_sp_fact_log ON sp_fact_log(project_id, key, id DESC);

-- Советы, которые владелец отклонил: второй раз их не предлагаем.
CREATE TABLE IF NOT EXISTS sp_rejections (
    project_id   BIGINT NOT NULL REFERENCES sp_projects(id) ON DELETE CASCADE,
    ident        TEXT NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, ident)
);
