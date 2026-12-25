-- Проверка продавца пересылкой: продавец сам публикует свою историю продаж
-- в Infragram. Без его согласия покупатель видит только возраст аккаунта и
-- признаки схем в тексте.
CREATE TABLE IF NOT EXISTS seller_public (
    owner_id      BIGINT PRIMARY KEY,
    published     BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
