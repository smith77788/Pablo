-- schema_v548: «Вместе дешевле» — цена падает от друзей (services/sales_group).
--
-- Клиент собирает компанию на товар и зовёт людей в любой чат; с каждым, кто
-- присоединился, цена снижается для всех, до потолка скидки, который задал
-- владелец. Цена, потолок и размер компании записаны в саму группу: правка
-- прайса не меняет обещанного тем, кто уже собрался.
--
-- group_buy_percent = 0 — берётся общая «Макс. скидка без оператора».
ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS group_buy_enabled BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS group_buy_percent INT NOT NULL DEFAULT 0;
ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS group_buy_size INT NOT NULL DEFAULT 5;
ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS group_buy_hours INT NOT NULL DEFAULT 24;

CREATE TABLE IF NOT EXISTS sales_groups (
    id              BIGSERIAL PRIMARY KEY,
    token           TEXT NOT NULL UNIQUE,
    owner_id        BIGINT NOT NULL,
    bot_id          BIGINT NOT NULL,
    persona_id      BIGINT NOT NULL REFERENCES bot_sales_personas(id) ON DELETE CASCADE,
    product_id      BIGINT NOT NULL,
    product_name    TEXT NOT NULL,
    creator_chat_id BIGINT NOT NULL,
    price_cents     BIGINT NOT NULL,
    max_percent     INT NOT NULL,
    size            INT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'won', 'expired')),
    closes_at       TIMESTAMPTZ NOT NULL,
    closed_at       TIMESTAMPTZ,
    reminded_at     TIMESTAMPTZ,
    settled_at      TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS sales_groups_open ON sales_groups (closes_at) WHERE settled_at IS NULL;
CREATE INDEX IF NOT EXISTS sales_groups_owner ON sales_groups (owner_id, created_at);

-- Один человек — один участник: повторное нажатие цену не снижает.
CREATE TABLE IF NOT EXISTS sales_group_members (
    id         BIGSERIAL PRIMARY KEY,
    group_id   BIGINT NOT NULL REFERENCES sales_groups(id) ON DELETE CASCADE,
    chat_id    BIGINT NOT NULL,
    username   TEXT NOT NULL DEFAULT '',
    name       TEXT NOT NULL DEFAULT '',
    invited_by BIGINT,
    order_id   BIGINT,
    joined_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (group_id, chat_id)
);

-- Живые карточки в чужих чатах: их бот правит при каждом новом участнике.
CREATE TABLE IF NOT EXISTS sales_group_cards (
    inline_message_id TEXT PRIMARY KEY,
    group_id          BIGINT NOT NULL REFERENCES sales_groups(id) ON DELETE CASCADE,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS sales_group_cards_group ON sales_group_cards (group_id);
