-- schema_v543: кошелёк клиента и товар-ссылка (services/sales_wallet, sales_showcase).
--
-- Клиент зовёт друзей своей ссылкой; когда заказ друга выполнен, часть суммы
-- приходит клиенту на баланс скидок этого магазина. Баланс сам уменьшает его
-- следующий заказ, но не больше заданной владельцем доли. Деньгами не выводится.
--
-- Одна запись на заказ и вид движения: повтор статуса не начислит дважды, а
-- отмена заказа снимает и начисление, и списание.
ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS wallet_enabled BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS wallet_percent INT NOT NULL DEFAULT 5;
ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS wallet_max_percent INT NOT NULL DEFAULT 30;
ALTER TABLE bot_sales_orders ADD COLUMN IF NOT EXISTS wallet_cents BIGINT NOT NULL DEFAULT 0;

CREATE TABLE IF NOT EXISTS sales_wallet_moves (
    id          BIGSERIAL PRIMARY KEY,
    owner_id    BIGINT NOT NULL,
    bot_id      BIGINT NOT NULL,
    chat_id     BIGINT NOT NULL,
    order_id    BIGINT NOT NULL REFERENCES bot_sales_orders(id) ON DELETE CASCADE,
    kind        TEXT NOT NULL CHECK (kind IN ('earn', 'spend')),
    cents       BIGINT NOT NULL,
    currency    TEXT NOT NULL,
    notified_at TIMESTAMPTZ,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (order_id, kind)
);
CREATE INDEX IF NOT EXISTS sales_wallet_moves_who ON sales_wallet_moves (bot_id, chat_id);

-- Живые карточки товара в чатах: цена и остаток на них обновляются сами.
CREATE TABLE IF NOT EXISTS sales_product_cards (
    inline_message_id TEXT PRIMARY KEY,
    product_id        BIGINT NOT NULL REFERENCES bot_sales_products(id) ON DELETE CASCADE,
    sharer_chat_id    BIGINT NOT NULL DEFAULT 0,
    shown             TEXT NOT NULL DEFAULT '',
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS sales_product_cards_product ON sales_product_cards (product_id);
