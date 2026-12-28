-- schema_v627: вечерняя распродажа остатков (services/evening_sale.py, изобретение №13).
-- У продавца скоропортящегося (еда, цветы, выпечка) к вечеру остаётся товар,
-- который завтра придётся списать. Скидка в пустоту не работает: о ней некому
-- узнать. Зато сеть ЗНАЕТ, кто именно сегодня искал это и не нашёл — у людей
-- есть поручения (services/buyer_errand). Им вечером и уходит предложение.
--
-- Цену решает владелец: скидка никогда не выходит за его собственный потолок
-- (bot_sales_personas.discount_max_percent). Если потолок не задан, распродажи
-- нет вовсе — сами мы цену не назначаем.
CREATE TABLE IF NOT EXISTS evening_sale_rules (
    persona_id   BIGINT      PRIMARY KEY REFERENCES bot_sales_personas(id) ON DELETE CASCADE,
    owner_id     BIGINT      NOT NULL,
    enabled      BOOLEAN     NOT NULL DEFAULT FALSE,
    from_hour    INT         NOT NULL DEFAULT 19,   -- с какого часа (по UTC) начинать
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_evening_sale_owner ON evening_sale_rules(owner_id);

-- Кому и о чём уже сказали сегодня: один человек — одно предложение по товару в день.
CREATE TABLE IF NOT EXISTS evening_sale_offers (
    id          BIGSERIAL PRIMARY KEY,
    product_id  BIGINT      NOT NULL,
    buyer_chat_id BIGINT    NOT NULL,
    percent     INT         NOT NULL DEFAULT 0,
    day         DATE        NOT NULL DEFAULT (now() AT TIME ZONE 'UTC')::date,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_evening_sale_once
    ON evening_sale_offers(product_id, buyer_chat_id, day);
