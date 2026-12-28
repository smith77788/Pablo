-- schema_v544: тайные намерения (services/sales_secret).
--
-- Люди говорят боту то, что не скажут вслух: свой потолок цены, «пойду, если
-- пойдёт ещё двое», «хочу выкупить долю». Чат видит только итог, который всех
-- устроил, совпадение видят только двое. Ответы лежат зашифрованными
-- (services/token_vault) и удаляются, как только круг закрыт.
CREATE TABLE IF NOT EXISTS secret_rounds (
    id         BIGSERIAL PRIMARY KEY,
    token      TEXT NOT NULL UNIQUE,
    kind       TEXT NOT NULL CHECK (kind IN ('choice', 'if', 'match')),
    title      TEXT NOT NULL,
    options    JSONB NOT NULL DEFAULT '[]'::jsonb,
    creator_id BIGINT NOT NULL,
    status     TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
    result     JSONB,
    used_at    TIMESTAMPTZ,
    closes_at  TIMESTAMPTZ,
    closed_at  TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS secret_rounds_open ON secret_rounds (closes_at) WHERE status = 'open';
CREATE INDEX IF NOT EXISTS secret_rounds_creator ON secret_rounds (creator_id, created_at);

CREATE TABLE IF NOT EXISTS secret_answers (
    id         BIGSERIAL PRIMARY KEY,
    round_id   BIGINT NOT NULL REFERENCES secret_rounds(id) ON DELETE CASCADE,
    user_id    BIGINT NOT NULL,
    name       TEXT NOT NULL DEFAULT '',
    body_enc   TEXT NOT NULL DEFAULT '',
    done       BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (round_id, user_id)
);

-- Кому о каком совпадении уже сказано: одно и то же не приходит дважды.
CREATE TABLE IF NOT EXISTS secret_matches (
    round_id BIGINT NOT NULL REFERENCES secret_rounds(id) ON DELETE CASCADE,
    pair_key TEXT NOT NULL,
    PRIMARY KEY (round_id, pair_key)
);

CREATE TABLE IF NOT EXISTS secret_cards (
    inline_message_id TEXT PRIMARY KEY,
    round_id          BIGINT NOT NULL REFERENCES secret_rounds(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS secret_cards_round ON secret_cards (round_id);
