-- Instagram имеет собственные идентификаторы: с Telegram их не объединяем.
CREATE TABLE IF NOT EXISTS instagram_accounts (
    id BIGSERIAL PRIMARY KEY,
    owner_id BIGINT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('personal', 'professional')),
    username TEXT NOT NULL,
    instagram_id TEXT UNIQUE,
    token_enc TEXT,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'disconnected')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (owner_id, username),
    UNIQUE (owner_id, id),
    CHECK (kind <> 'professional' OR instagram_id IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS instagram_threads (
    id BIGSERIAL PRIMARY KEY,
    owner_id BIGINT NOT NULL,
    account_id BIGINT NOT NULL,
    peer_id TEXT,
    peer_username TEXT NOT NULL DEFAULT '',
    peer_name TEXT NOT NULL DEFAULT '',
    stage TEXT NOT NULL DEFAULT 'lead' CHECK (stage IN ('lead', 'contact', 'proposal', 'negotiation', 'won', 'lost')),
    tags TEXT[] NOT NULL DEFAULT '{}',
    note TEXT NOT NULL DEFAULT '',
    opted_out BOOLEAN NOT NULL DEFAULT FALSE,
    last_incoming_at TIMESTAMPTZ,
    last_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    unread INTEGER NOT NULL DEFAULT 0 CHECK (unread >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY (owner_id, account_id) REFERENCES instagram_accounts(owner_id, id),
    UNIQUE (account_id, peer_id),
    UNIQUE (owner_id, id)
);
CREATE UNIQUE INDEX IF NOT EXISTS instagram_manual_contact_identity
    ON instagram_threads (account_id, lower(peer_username)) WHERE peer_id IS NULL;
CREATE INDEX IF NOT EXISTS instagram_threads_owner_activity
    ON instagram_threads (owner_id, last_at DESC, id DESC);

CREATE TABLE IF NOT EXISTS instagram_messages (
    id BIGSERIAL PRIMARY KEY,
    owner_id BIGINT NOT NULL,
    thread_id BIGINT NOT NULL,
    remote_id TEXT UNIQUE,
    request_id TEXT,
    direction TEXT NOT NULL CHECK (direction IN ('incoming', 'outgoing')),
    text_enc TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('received', 'sending', 'sent', 'failed', 'unknown')),
    error TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY (owner_id, thread_id) REFERENCES instagram_threads(owner_id, id),
    UNIQUE (owner_id, request_id)
);
CREATE INDEX IF NOT EXISTS instagram_messages_thread_activity
    ON instagram_messages (owner_id, thread_id, created_at DESC, id DESC);
