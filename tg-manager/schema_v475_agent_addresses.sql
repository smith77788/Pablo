-- schema_v475: адрес представителя (services/agent_address) — ссылка на
-- ИИ-представителя человека или бизнеса на ботах-хозяевах Infragram.

-- Боты-хозяева: обычные боты платформы, на которых живут мгновенные адреса.
CREATE TABLE IF NOT EXISTS agent_host_bots (
    bot_id      BIGINT PRIMARY KEY,
    is_active   BOOLEAN NOT NULL DEFAULT TRUE,
    capacity    INT     NOT NULL DEFAULT 5000 CHECK (capacity > 0),
    added_by    BIGINT  NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS agent_addresses (
    id            BIGSERIAL PRIMARY KEY,
    owner_id      BIGINT NOT NULL,
    slug          TEXT   NOT NULL,
    display_name  TEXT   NOT NULL,
    about         TEXT   NOT NULL DEFAULT '',
    kind          TEXT   NOT NULL DEFAULT 'person' CHECK (kind IN ('person', 'business')),
    status        TEXT   NOT NULL DEFAULT 'active'
                  CHECK (status IN ('active', 'paused', 'suspended', 'deleted')),
    host_bot_id   BIGINT,
    own_bot_id    BIGINT,
    rules         JSONB  NOT NULL DEFAULT '{}'::jsonb,
    origin_slug   TEXT,
    report_count  INT    NOT NULL DEFAULT 0,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    paused_at     TIMESTAMPTZ,
    deleted_at    TIMESTAMPTZ
);
-- Имя занято, пока адрес жив; удалённое держится отдельно (agent_slug_holds).
CREATE UNIQUE INDEX IF NOT EXISTS agent_addresses_slug_live
    ON agent_addresses (slug) WHERE status <> 'deleted';
CREATE INDEX IF NOT EXISTS agent_addresses_owner ON agent_addresses (owner_id);
CREATE INDEX IF NOT EXISTS agent_addresses_own_bot ON agent_addresses (own_bot_id)
    WHERE own_bot_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS agent_slug_holds (
    slug        TEXT PRIMARY KEY,
    owner_id    BIGINT NOT NULL,
    held_until  TIMESTAMPTZ NOT NULL
);

-- Согласие владельца по каждой цели: версия текста, когда дано, когда отозвано.
CREATE TABLE IF NOT EXISTS agent_address_consents (
    id           BIGSERIAL PRIMARY KEY,
    owner_id     BIGINT NOT NULL,
    address_id   BIGINT REFERENCES agent_addresses(id) ON DELETE CASCADE,
    purpose      TEXT   NOT NULL CHECK (purpose IN ('serve', 'history', 'market', 'growth')),
    version      TEXT   NOT NULL,
    granted_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    withdrawn_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS agent_address_consents_addr ON agent_address_consents (address_id, purpose);

-- Чат посетителя с адресом на конкретном боте (кто сам написал).
CREATE TABLE IF NOT EXISTS agent_address_chats (
    bot_id        BIGINT NOT NULL,
    chat_id       BIGINT NOT NULL,
    address_id    BIGINT NOT NULL REFERENCES agent_addresses(id) ON DELETE CASCADE,
    introduced    BOOLEAN NOT NULL DEFAULT FALSE,
    invited       BOOLEAN NOT NULL DEFAULT FALSE,
    window_start  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    window_count  INT    NOT NULL DEFAULT 0,
    started_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (bot_id, chat_id)
);
CREATE INDEX IF NOT EXISTS agent_address_chats_addr ON agent_address_chats (address_id);

-- Переписка хранится только при согласии владельца на цель 'history'.
CREATE TABLE IF NOT EXISTS agent_address_messages (
    id          BIGSERIAL PRIMARY KEY,
    address_id  BIGINT NOT NULL REFERENCES agent_addresses(id) ON DELETE CASCADE,
    chat_id     BIGINT NOT NULL,
    direction   TEXT   NOT NULL CHECK (direction IN ('in', 'out')),
    body        TEXT   NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS agent_address_messages_chat ON agent_address_messages (address_id, chat_id, id);

-- Заявка владельцу: то, на что представитель сам «да» не говорит.
CREATE TABLE IF NOT EXISTS agent_address_requests (
    id           BIGSERIAL PRIMARY KEY,
    address_id   BIGINT NOT NULL REFERENCES agent_addresses(id) ON DELETE CASCADE,
    owner_id     BIGINT NOT NULL,
    bot_id       BIGINT NOT NULL,
    chat_id      BIGINT NOT NULL,
    kind         TEXT   NOT NULL CHECK (kind IN ('deal', 'discount', 'human', 'question')),
    text         TEXT   NOT NULL,
    terms        JSONB  NOT NULL DEFAULT '{}'::jsonb,
    status       TEXT   NOT NULL DEFAULT 'pending'
                 CHECK (status IN ('pending', 'yes', 'no', 'self', 'expired')),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    decided_at   TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS agent_address_requests_owner ON agent_address_requests (owner_id, status);

CREATE TABLE IF NOT EXISTS agent_address_reports (
    address_id   BIGINT NOT NULL REFERENCES agent_addresses(id) ON DELETE CASCADE,
    reporter_id  BIGINT NOT NULL,
    reason       TEXT   NOT NULL DEFAULT '',
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (address_id, reporter_id)
);
