-- schema_v453: «Честная цена с печатью» поверх «Тайной цены» (services/blind_price).
--
-- В «Тайной цене» сделка шла по цене клиента, и клиенту было выгодно занижать.
-- В честном режиме цена сделки выбирается и запечатывается ДО того, как клиент
-- назовёт свою сумму: клиент видит печать (отпечаток SHA-256 цены и соли),
-- сделка проходит по запечатанной цене, если его сумма не ниже. Названная сумма
-- на цену не влияет, поэтому занижать бессмысленно; после сделки цена и соль
-- раскрываются, и печать можно проверить. Включается владельцем.
ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS blind_price_sealed BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE blind_price_bids ADD COLUMN IF NOT EXISTS sealed_cents BIGINT;
ALTER TABLE blind_price_bids ADD COLUMN IF NOT EXISTS seal_salt TEXT;
ALTER TABLE blind_price_bids ADD COLUMN IF NOT EXISTS seal_hash TEXT;
