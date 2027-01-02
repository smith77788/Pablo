-- schema_v550: операционная система Гео-Сети (services/geo_os).
-- Проект — это ЖЕЛАЕМАЯ сеть; она версионируется отдельно от исполнения.
-- Созданием объектов по-прежнему занимаются global_presence_plans и очередь
-- операций, здесь хранится только замысел, подтверждение и журнал.
CREATE TABLE IF NOT EXISTS geo_projects (
    id           BIGSERIAL PRIMARY KEY,
    owner_id     BIGINT NOT NULL,
    name         TEXT NOT NULL,
    head_no      INTEGER NOT NULL DEFAULT 1,
    request_key  TEXT NOT NULL,
    archived_at  TIMESTAMPTZ,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (owner_id, request_key)
);

-- Версии не меняются: правка — это новая строка.
CREATE TABLE IF NOT EXISTS geo_project_versions (
    project_id    BIGINT NOT NULL REFERENCES geo_projects(id) ON DELETE CASCADE,
    version_no    INTEGER NOT NULL,
    design        JSONB NOT NULL,
    digest        TEXT NOT NULL,
    source        TEXT NOT NULL DEFAULT 'edit',
    note          TEXT NOT NULL DEFAULT '',
    restored_from INTEGER,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, version_no)
);

-- Собранный план вместе со снимком фактов: по ним план пересобирается один в один.
CREATE TABLE IF NOT EXISTS geo_project_plans (
    id           BIGSERIAL PRIMARY KEY,
    project_id   BIGINT NOT NULL REFERENCES geo_projects(id) ON DELETE CASCADE,
    version_no   INTEGER NOT NULL,
    digest       TEXT NOT NULL,
    facts        JSONB NOT NULL,
    addresses    JSONB NOT NULL,
    status       TEXT NOT NULL DEFAULT 'approved'
                 CHECK (status IN ('approved', 'launched', 'void')),
    void_reason  TEXT,
    gp_plan_ids  INTEGER[] NOT NULL DEFAULT '{}',
    approved_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    launched_at  TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS geo_project_plans_project ON geo_project_plans (project_id, id DESC);
CREATE UNIQUE INDEX IF NOT EXISTS geo_project_plans_one_approval
    ON geo_project_plans (project_id) WHERE status = 'approved';

-- Какой ресурс проекта какому объекту соответствует: через цель запуска
-- (target_id) или через уже существующий ресурс каталога (object_id).
CREATE TABLE IF NOT EXISTS geo_project_bindings (
    project_id  BIGINT NOT NULL REFERENCES geo_projects(id) ON DELETE CASCADE,
    address     TEXT NOT NULL,
    kind        TEXT NOT NULL CHECK (kind IN ('channel', 'group', 'bot')),
    source      TEXT NOT NULL CHECK (source IN ('launch', 'adopt', 'import')),
    target_id   INTEGER,
    object_id   BIGINT,
    last_state  TEXT,
    last_stage  TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, address),
    CHECK (num_nonnulls(target_id, object_id) = 1)
);

CREATE TABLE IF NOT EXISTS geo_project_events (
    id          BIGSERIAL PRIMARY KEY,
    project_id  BIGINT NOT NULL REFERENCES geo_projects(id) ON DELETE CASCADE,
    at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    stage       TEXT NOT NULL CHECK (stage IN
                ('intent', 'approval', 'queued', 'partial', 'error', 'unknown', 'actual', 'void')),
    address     TEXT,
    source      TEXT NOT NULL,
    text        TEXT NOT NULL,
    detail      JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS geo_project_events_project ON geo_project_events (project_id, id DESC);

-- Когда Telegram последний раз ДЕЙСТВИТЕЛЬНО ответил про канал. last_drift_check
-- ставится и тогда, когда проверить было нечем, поэтому доказательством не служит.
ALTER TABLE managed_channels ADD COLUMN IF NOT EXISTS tg_seen_at TIMESTAMPTZ;
