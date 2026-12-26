-- schema_v642: оплата в USDT (TRC-20) для магазина «Услуги и поставщики» и
-- платного входа в сообщества (services/usdt_checkout.py).
--
-- Перевод TRC-20 не несёт комментария, поэтому счёт узнаётся по сумме до
-- цента: у каждого открытого счёта на одном кошельке своя сумма
-- (services/usdt_invoice.pick_amount учитывает и payments, и эту таблицу).
-- Автопроверка (services/payment_checker) сверяет переводы и сама отмечает
-- оплату: заказ магазина выдаётся, человек входит в сообщество.
CREATE TABLE IF NOT EXISTS usdt_checkouts (
    id            BIGSERIAL PRIMARY KEY,
    kind          TEXT NOT NULL CHECK (kind IN ('mp', 'cb')),
    ref           TEXT NOT NULL,            -- mp: checkout_ref корзины; cb: id счёта cb_core_invoices
    buyer_id      BIGINT NOT NULL,
    wallet        TEXT NOT NULL,
    amount        NUMERIC(18,6) NOT NULL CHECK (amount > 0),
    status        TEXT NOT NULL DEFAULT 'pending'
                  CHECK (status IN ('pending', 'confirmed', 'expired')),
    tx_hash       TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at    TIMESTAMPTZ NOT NULL,
    confirmed_at  TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_usdt_checkouts_ref ON usdt_checkouts(kind, ref);
CREATE UNIQUE INDEX IF NOT EXISTS uq_usdt_checkouts_tx ON usdt_checkouts(tx_hash) WHERE tx_hash IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_usdt_checkouts_open ON usdt_checkouts(wallet, created_at)
    WHERE confirmed_at IS NULL;

-- Платный вход в сообщество: цена в USDT (целые доллары) и кошелёк владельца,
-- на который приходят переводы. Цены в звёздах остаются как были.
ALTER TABLE cb_core_settings ADD COLUMN IF NOT EXISTS join_usdt   INTEGER NOT NULL DEFAULT 0;
ALTER TABLE cb_core_settings ADD COLUMN IF NOT EXISTS renew_usdt  INTEGER NOT NULL DEFAULT 0;
ALTER TABLE cb_core_settings ADD COLUMN IF NOT EXISTS usdt_wallet TEXT NOT NULL DEFAULT '';

-- Счёт и списание в сообществе: звёзды ИЛИ USDT (в центах).
ALTER TABLE cb_core_invoices ADD COLUMN IF NOT EXISTS usdt_cents INTEGER NOT NULL DEFAULT 0;
ALTER TABLE cb_core_invoices DROP CONSTRAINT IF EXISTS cb_core_invoices_stars_check;
ALTER TABLE cb_core_invoices ADD CONSTRAINT cb_core_invoices_stars_check
    CHECK (stars > 0 OR usdt_cents > 0);
ALTER TABLE cb_core_charges ADD COLUMN IF NOT EXISTS usdt_cents INTEGER NOT NULL DEFAULT 0;
