-- schema_v621: поручения покупателя (services/buyer_errand.py, изобретение №4).
-- Покупатель говорит боту «хочу пуховик до 5000 до пятницы» — сеть сама следит
-- за товарами продавцов, открывших показ в поиске, и присылает ПЕРВОЕ
-- предложение, которое укладывается в рамки. Купить или нет, решает человек.
--
-- Почему таблица, а не память процесса: поручение живёт днями и переживает
-- перезапуск, а присылать его повторно нельзя — человек не просил рассылку.
CREATE TABLE IF NOT EXISTS buyer_errands (
    id              BIGSERIAL PRIMARY KEY,
    buyer_chat_id   BIGINT      NOT NULL,
    bot_id          BIGINT,                 -- в каком боте человек оставил поручение
    query_text      TEXT        NOT NULL,   -- как сказал человек, его словами
    max_price       BIGINT,                 -- потолок в валюте запроса, NULL — без потолка
    deadline        TIMESTAMPTZ,            -- «до пятницы»; NULL — пока не снимут
    status          TEXT        NOT NULL DEFAULT 'active',  -- active|done|expired|cancelled
    found_product   BIGINT,                 -- что нашли (bot_sales_products.id)
    found_at        TIMESTAMPTZ,
    checked_at      TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- Обход берёт только живые поручения и самые давно не проверенные.
CREATE INDEX IF NOT EXISTS idx_buyer_errands_due
    ON buyer_errands(checked_at NULLS FIRST, id) WHERE status = 'active';
-- Свои поручения человек видит по chat_id: это и его список, и предел числа.
CREATE INDEX IF NOT EXISTS idx_buyer_errands_buyer
    ON buyer_errands(buyer_chat_id, status, id DESC);
