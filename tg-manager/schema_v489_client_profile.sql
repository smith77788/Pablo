-- schema_v489: профиль, который клиент носит с собой (services/client_profile).
-- Данные клиента — его; бизнес видит их только по доступу, который клиент
-- сам открыл и может закрыть.
CREATE TABLE IF NOT EXISTS client_profiles (
    telegram_user_id BIGINT PRIMARY KEY,
    data             JSONB NOT NULL DEFAULT '{}'::jsonb,
    editing_until    TIMESTAMPTZ,
    editing_bot_id   BIGINT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS client_profile_grants (
    telegram_user_id BIGINT NOT NULL,
    owner_id         BIGINT NOT NULL,
    granted_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    revoked_at       TIMESTAMPTZ,
    PRIMARY KEY (telegram_user_id, owner_id)
);
CREATE INDEX IF NOT EXISTS client_profile_grants_owner ON client_profile_grants (owner_id)
    WHERE revoked_at IS NULL;
