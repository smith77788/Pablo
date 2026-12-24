-- schema_v546: «Забытые деньги» (services/sales_forgotten).
--
-- Кто спрашивал о покупке и не получил ответа. Вопрос клиента лежит
-- зашифрованным, как всё в Хранилище, и через 30 дней строка удаляется.
CREATE TABLE IF NOT EXISTS sales_forgotten (
    id          BIGSERIAL PRIMARY KEY,
    owner_id    BIGINT NOT NULL,
    peer_id     BIGINT NOT NULL,
    account_id  BIGINT,
    access_hash BIGINT,
    username    TEXT NOT NULL DEFAULT '',
    name        TEXT NOT NULL DEFAULT '',
    ask_enc     TEXT NOT NULL,
    asked_at    TIMESTAMPTZ NOT NULL,
    status      TEXT NOT NULL DEFAULT 'new' CHECK (status IN ('new', 'sending', 'sent', 'skipped')),
    acted_at    TIMESTAMPTZ,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (owner_id, peer_id)
);
