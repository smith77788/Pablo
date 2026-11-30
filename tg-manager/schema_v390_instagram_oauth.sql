-- Код OAuth и токены в этой таблице не хранятся: только хеши одноразовых привязок.
CREATE TABLE IF NOT EXISTS instagram_oauth_states (
    state_hash TEXT PRIMARY KEY CHECK (state_hash ~ '^[a-f0-9]{64}$'),
    browser_hash TEXT NOT NULL CHECK (browser_hash ~ '^[a-f0-9]{64}$'),
    owner_id BIGINT NOT NULL,
    client_id TEXT NOT NULL,
    redirect_uri TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL DEFAULT (now() + interval '10 minutes'),
    used_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS instagram_oauth_states_owner_expiry
    ON instagram_oauth_states (owner_id, expires_at);

ALTER TABLE instagram_accounts ADD COLUMN IF NOT EXISTS token_issued_at TIMESTAMPTZ;
ALTER TABLE instagram_accounts ADD COLUMN IF NOT EXISTS token_expires_at TIMESTAMPTZ;
ALTER TABLE instagram_accounts ADD COLUMN IF NOT EXISTS token_refreshed_at TIMESTAMPTZ;
