-- schema_v476: «своё имя» для адреса представителя (services/agent_address):
-- владелец сам создаёт бота @…_bot по ссылке Manager Mode, и созданный бот
-- становится адресом. Заявка живёт сутки и принадлежит только владельцу.
CREATE TABLE IF NOT EXISTS agent_own_bot_claims (
    owner_id    BIGINT NOT NULL,
    address_id  BIGINT NOT NULL REFERENCES agent_addresses(id) ON DELETE CASCADE,
    username    TEXT   NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (owner_id, address_id)
);

-- Один бот — один живой адрес.
CREATE UNIQUE INDEX IF NOT EXISTS agent_addresses_own_bot_live
    ON agent_addresses (own_bot_id) WHERE own_bot_id IS NOT NULL AND status <> 'deleted';
