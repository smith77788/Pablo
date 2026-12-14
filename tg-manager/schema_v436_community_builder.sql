-- Community Builder: развёртывание и управление Telegram-сообществами
-- (services/community_builder, services/community_society, services/community_ai).
--
-- Сообщество — существующая супергруппа владельца, в которой основной бот
-- Infragram — администратор. Конфигурация (разделы-топики, правила, приветствие,
-- стартовые материалы) хранится целиком в cb_communities.config; что из неё уже
-- развёрнуто в Telegram — в журнале cb_deploy_items (ключ элемента + отпечаток
-- содержимого). Повторный запуск сверяется с журналом: существующий раздел не
-- создаётся второй раз, изменённый — правится на месте.
--
-- Только CREATE ... IF NOT EXISTS, идемпотентно.

CREATE TABLE IF NOT EXISTS cb_templates (
    id          BIGSERIAL PRIMARY KEY,
    owner_id    BIGINT NOT NULL,
    key         TEXT NOT NULL,
    title       TEXT NOT NULL,
    kind        TEXT NOT NULL DEFAULT 'custom',
    description TEXT NOT NULL DEFAULT '',
    config      JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (owner_id, key)
);

CREATE TABLE IF NOT EXISTS cb_communities (
    id             BIGSERIAL PRIMARY KEY,
    owner_id       BIGINT NOT NULL,
    tg_chat_id     BIGINT NOT NULL,
    title          TEXT NOT NULL DEFAULT '',
    template_key   TEXT NOT NULL DEFAULT '',
    config         JSONB NOT NULL DEFAULT '{}'::jsonb,
    ai_settings    JSONB NOT NULL DEFAULT '{}'::jsonb,
    status         TEXT NOT NULL DEFAULT 'draft'
                   CHECK (status IN ('draft', 'deploying', 'deployed', 'partial', 'failed', 'archived')),
    chat_info      JSONB NOT NULL DEFAULT '{}'::jsonb,
    last_op_id     BIGINT,
    last_deploy_at TIMESTAMPTZ,
    last_result    JSONB,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (owner_id, tg_chat_id)
);
CREATE INDEX IF NOT EXISTS idx_cb_communities_chat ON cb_communities(tg_chat_id);

CREATE TABLE IF NOT EXISTS cb_deploy_items (
    id            BIGSERIAL PRIMARY KEY,
    community_id  BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    item_key      TEXT NOT NULL,
    kind          TEXT NOT NULL,
    tg_thread_id  BIGINT,
    tg_message_id BIGINT,
    content_hash  TEXT NOT NULL DEFAULT '',
    status        TEXT NOT NULL DEFAULT 'claimed'
                  CHECK (status IN ('claimed', 'done', 'failed')),
    error         TEXT,
    op_id         BIGINT,
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (community_id, item_key)
);

CREATE TABLE IF NOT EXISTS cb_members (
    id              BIGSERIAL PRIMARY KEY,
    community_id    BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    tg_user_id      BIGINT NOT NULL,
    username        TEXT NOT NULL DEFAULT '',
    full_name       TEXT NOT NULL DEFAULT '',
    specialization  TEXT NOT NULL DEFAULT '',
    interests       TEXT[] NOT NULL DEFAULT '{}',
    company         TEXT NOT NULL DEFAULT '',
    about           TEXT NOT NULL DEFAULT '',
    looking_for     TEXT NOT NULL DEFAULT '',
    role            TEXT NOT NULL DEFAULT 'member'
                    CHECK (role IN ('member', 'expert', 'partner', 'moderator', 'admin')),
    verified        BOOLEAN NOT NULL DEFAULT FALSE,
    verified_at     TIMESTAMPTZ,
    verify_note     TEXT NOT NULL DEFAULT '',
    reputation      INTEGER NOT NULL DEFAULT 0,
    messages        INTEGER NOT NULL DEFAULT 0,
    in_chat         BOOLEAN NOT NULL DEFAULT TRUE,
    banned          BOOLEAN NOT NULL DEFAULT FALSE,
    joined_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at    TIMESTAMPTZ,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (community_id, tg_user_id)
);
CREATE INDEX IF NOT EXISTS idx_cb_members_spec ON cb_members(community_id, lower(specialization));

CREATE TABLE IF NOT EXISTS cb_companies (
    id             BIGSERIAL PRIMARY KEY,
    community_id   BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    name           TEXT NOT NULL,
    category       TEXT NOT NULL DEFAULT '',
    description    TEXT NOT NULL DEFAULT '',
    website        TEXT NOT NULL DEFAULT '',
    contact_user_id BIGINT,
    verified       BOOLEAN NOT NULL DEFAULT FALSE,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (community_id, name)
);

CREATE TABLE IF NOT EXISTS cb_listings (
    id             BIGSERIAL PRIMARY KEY,
    community_id   BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    kind           TEXT NOT NULL CHECK (kind IN ('offer', 'request', 'service', 'job', 'project', 'partnership')),
    author_user_id BIGINT,
    author_name    TEXT NOT NULL DEFAULT '',
    title          TEXT NOT NULL,
    body           TEXT NOT NULL DEFAULT '',
    tags           TEXT[] NOT NULL DEFAULT '{}',
    status         TEXT NOT NULL DEFAULT 'pending'
                   CHECK (status IN ('pending', 'approved', 'published', 'rejected', 'closed')),
    reject_reason  TEXT NOT NULL DEFAULT '',
    tg_message_id  BIGINT,
    source         TEXT NOT NULL DEFAULT 'chat',
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_cb_listings_status ON cb_listings(community_id, status, kind);

CREATE TABLE IF NOT EXISTS cb_reputation_events (
    id           BIGSERIAL PRIMARY KEY,
    community_id BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    from_user_id BIGINT NOT NULL,
    to_user_id   BIGINT NOT NULL,
    delta        INTEGER NOT NULL,
    reason       TEXT NOT NULL DEFAULT '',
    day          DATE NOT NULL DEFAULT CURRENT_DATE,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (community_id, from_user_id, to_user_id, day)
);

CREATE TABLE IF NOT EXISTS cb_kb_articles (
    id            BIGSERIAL PRIMARY KEY,
    community_id  BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    section_key   TEXT NOT NULL DEFAULT '',
    title         TEXT NOT NULL,
    body          TEXT NOT NULL,
    tags          TEXT[] NOT NULL DEFAULT '{}',
    source        TEXT NOT NULL DEFAULT 'owner',
    status        TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'outdated', 'archived')),
    tg_message_id BIGINT,
    reviewed_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (community_id, title)
);

CREATE TABLE IF NOT EXISTS cb_events (
    id            BIGSERIAL PRIMARY KEY,
    community_id  BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    kind          TEXT NOT NULL CHECK (kind IN ('poll', 'event')),
    section_key   TEXT NOT NULL DEFAULT '',
    title         TEXT NOT NULL,
    details       TEXT NOT NULL DEFAULT '',
    options       JSONB NOT NULL DEFAULT '[]'::jsonb,
    starts_at     TIMESTAMPTZ,
    status        TEXT NOT NULL DEFAULT 'draft'
                  CHECK (status IN ('draft', 'scheduled', 'published', 'failed', 'cancelled')),
    tg_message_id BIGINT,
    op_id         BIGINT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS cb_clubs (
    id            BIGSERIAL PRIMARY KEY,
    community_id  BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    tg_chat_id    BIGINT NOT NULL,
    title         TEXT NOT NULL DEFAULT '',
    access_rule   JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (community_id, tg_chat_id)
);

CREATE TABLE IF NOT EXISTS cb_club_invites (
    id            BIGSERIAL PRIMARY KEY,
    club_id       BIGINT NOT NULL REFERENCES cb_clubs(id) ON DELETE CASCADE,
    tg_user_id    BIGINT NOT NULL,
    invite_link   TEXT NOT NULL DEFAULT '',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (club_id, tg_user_id)
);

CREATE TABLE IF NOT EXISTS cb_activity_daily (
    community_id  BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    day           DATE NOT NULL,
    thread_id     BIGINT NOT NULL DEFAULT 0,
    messages      INTEGER NOT NULL DEFAULT 0,
    joins         INTEGER NOT NULL DEFAULT 0,
    leaves        INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (community_id, day, thread_id)
);

CREATE TABLE IF NOT EXISTS cb_ai_drafts (
    id            BIGSERIAL PRIMARY KEY,
    community_id  BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    kind          TEXT NOT NULL,
    section_key   TEXT NOT NULL DEFAULT '',
    title         TEXT NOT NULL DEFAULT '',
    body          TEXT NOT NULL,
    sources       JSONB NOT NULL DEFAULT '[]'::jsonb,
    fact_check    JSONB NOT NULL DEFAULT '{}'::jsonb,
    status        TEXT NOT NULL DEFAULT 'draft'
                  CHECK (status IN ('draft', 'approved', 'scheduled', 'published', 'rejected', 'failed')),
    scheduled_for TIMESTAMPTZ,
    op_id         BIGINT,
    tg_message_id BIGINT,
    created_by    TEXT NOT NULL DEFAULT 'ai',
    -- Ключ периода дайджеста ('daily:2026-12-14'): один дайджест на период,
    -- даже если расписание пройдёт дважды (две реплики, рестарт).
    dedup_key     TEXT,
    error         TEXT NOT NULL DEFAULT '',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    published_at  TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_cb_ai_drafts_dedup ON cb_ai_drafts(community_id, dedup_key) WHERE dedup_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_cb_ai_drafts_status ON cb_ai_drafts(community_id, status, created_at DESC);

CREATE TABLE IF NOT EXISTS cb_ai_sources (
    id            BIGSERIAL PRIMARY KEY,
    community_id  BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    title         TEXT NOT NULL DEFAULT '',
    url           TEXT NOT NULL,
    enabled       BOOLEAN NOT NULL DEFAULT TRUE,
    last_fetch_at TIMESTAMPTZ,
    last_error    TEXT NOT NULL DEFAULT '',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (community_id, url)
);

CREATE TABLE IF NOT EXISTS cb_mod_log (
    id            BIGSERIAL PRIMARY KEY,
    community_id  BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    actor         TEXT NOT NULL DEFAULT '',
    action        TEXT NOT NULL,
    target_user_id BIGINT,
    details       TEXT NOT NULL DEFAULT '',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_cb_mod_log_comm ON cb_mod_log(community_id, created_at DESC);
