-- schema_v560: жизненный цикл ресурсов (services/resource_lifecycle).
-- Замысел (версии настроек), факты (что ответил Telegram), запросы на сверку и
-- исправление, черновики публикаций. Ресурс адресуется парой (origin, ref):
--   farm          — farm_resources.id
--   channel       — managed_channels.id
--   bot           — managed_bots.id
--   farm_profile  — farm_profiles.id (только версии)

ALTER TABLE farm_profiles
    ADD COLUMN IF NOT EXISTS purpose TEXT,
    ADD COLUMN IF NOT EXISTS language TEXT NOT NULL DEFAULT 'ru',
    ADD COLUMN IF NOT EXISTS backup_admin BOOLEAN;

-- Версии только добавляются: восстановление — это новая версия с прежними значениями.
CREATE TABLE IF NOT EXISTS rl_revisions (
    owner_id   BIGINT NOT NULL,
    origin     TEXT NOT NULL CHECK (origin IN ('farm', 'channel', 'bot', 'farm_profile')),
    ref        BIGINT NOT NULL,
    rev        INTEGER NOT NULL CHECK (rev > 0),
    layer      JSONB NOT NULL,
    note       TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (owner_id, origin, ref, rev)
);

-- Последний известный факт о каждом свойстве.
CREATE TABLE IF NOT EXISTS rl_facts (
    owner_id BIGINT NOT NULL,
    origin   TEXT NOT NULL CHECK (origin IN ('farm', 'channel', 'bot')),
    ref      BIGINT NOT NULL,
    field    TEXT NOT NULL,
    value    JSONB,
    outcome  TEXT NOT NULL
             CHECK (outcome IN ('attempting', 'confirmed', 'recorded', 'refused', 'unknown')),
    source   TEXT NOT NULL,
    reason   TEXT NOT NULL DEFAULT '',
    at       TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (owner_id, origin, ref, field)
);

-- Журнал изменений фактов: строка только когда изменились значение или исход,
-- поэтому ежедневная сверка без перемен журнал не растит.
CREATE TABLE IF NOT EXISTS rl_fact_events (
    id       BIGSERIAL PRIMARY KEY,
    owner_id BIGINT NOT NULL,
    origin   TEXT NOT NULL,
    ref      BIGINT NOT NULL,
    field    TEXT NOT NULL,
    value    JSONB,
    outcome  TEXT NOT NULL,
    source   TEXT NOT NULL,
    reason   TEXT NOT NULL DEFAULT '',
    at       TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rl_fact_events_resource
    ON rl_fact_events (owner_id, origin, ref, id DESC);

-- Запрос к исполнителю фермы. want — точные значения, которые он подтвердил.
CREATE TABLE IF NOT EXISTS rl_requests (
    id          BIGSERIAL PRIMARY KEY,
    owner_id    BIGINT NOT NULL,
    origin      TEXT NOT NULL CHECK (origin IN ('farm', 'channel', 'bot')),
    ref         BIGINT NOT NULL,
    kind        TEXT NOT NULL CHECK (kind IN ('verify', 'repair')),
    want        JSONB NOT NULL DEFAULT '{}'::jsonb,
    status      TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'running', 'done', 'partial', 'failed', 'unknown', 'cancelled')),
    note        TEXT NOT NULL DEFAULT '',
    not_before  TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at  TIMESTAMPTZ,
    finished_at TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_rl_requests_live
    ON rl_requests (owner_id, origin, ref, kind) WHERE status IN ('pending', 'running');
CREATE INDEX IF NOT EXISTS idx_rl_requests_due
    ON rl_requests (owner_id, not_before) WHERE status IN ('pending', 'running');

-- Уже созданные заказы дособираются по прежнему правилу (срок); новые — только из готовых ресурсов.
ALTER TABLE farm_orders ADD COLUMN IF NOT EXISTS only_ready BOOLEAN NOT NULL DEFAULT FALSE;

CREATE TABLE IF NOT EXISTS rl_drafts (
    id            BIGSERIAL PRIMARY KEY,
    owner_id      BIGINT NOT NULL,
    ref           BIGINT NOT NULL REFERENCES farm_resources(id) ON DELETE CASCADE,
    status        TEXT NOT NULL DEFAULT 'draft'
                  CHECK (status IN ('draft', 'approved', 'sending', 'published', 'scheduled',
                                    'unknown', 'refused', 'withdrawn')),
    version       INTEGER NOT NULL DEFAULT 1,
    approval_hash TEXT,
    context_hash  TEXT,
    publish_after TIMESTAMPTZ,
    msg_id        BIGINT,
    note          TEXT NOT NULL DEFAULT '',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_rl_drafts_owner ON rl_drafts (owner_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_rl_drafts_ready ON rl_drafts (ref, publish_after) WHERE status = 'approved';

CREATE TABLE IF NOT EXISTS rl_draft_versions (
    draft_id   BIGINT NOT NULL REFERENCES rl_drafts(id) ON DELETE CASCADE,
    version    INTEGER NOT NULL,
    body       TEXT NOT NULL,
    proofs     JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (draft_id, version)
);
