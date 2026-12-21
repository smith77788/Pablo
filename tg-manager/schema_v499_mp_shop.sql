-- schema_v499: магазин «Услуги и поставщики» (services/mp_shop.py).
-- До этого раздел был только списком: заказа, оплаты, склада и выплат не было.
-- Теперь: заказ с оплатой, автовыдача со склада поставщика, ручная выдача со
-- статусами и перепиской, отзывы, баланс поставщика и заявки на выплату.
-- Деньги — в центах (BIGINT). Приём оплаты и выплаты закрыты рубильниками
-- платформы (MP_SHOP_SALES_ENABLED, MP_SHOP_PAYOUTS_ENABLED), по умолчанию off.

-- Как услуга выдаётся: 'auto' — со склада сразу после оплаты, 'manual' — поставщик сам.
ALTER TABLE mp_services ADD COLUMN IF NOT EXISTS delivery_mode TEXT NOT NULL DEFAULT 'manual';
ALTER TABLE mp_services ADD COLUMN IF NOT EXISTS sold_count INT NOT NULL DEFAULT 0;
ALTER TABLE mp_services ADD COLUMN IF NOT EXISTS rating NUMERIC(3,2) NOT NULL DEFAULT 0;
ALTER TABLE mp_services ADD COLUMN IF NOT EXISTS reviews_count INT NOT NULL DEFAULT 0;
-- Обложка карточки на витрине: один эмодзи, который выбирает поставщик.
ALTER TABLE mp_services ADD COLUMN IF NOT EXISTS cover TEXT NOT NULL DEFAULT '';

-- Склад автовыдачи: одна строка — одна выдаваемая позиция (ключ, аккаунт, ссылка).
-- payload_enc — token_vault (AES-256-GCM); payload_fp — HMAC для отсева дублей.
CREATE TABLE IF NOT EXISTS mp_stock_items (
    id          BIGSERIAL PRIMARY KEY,
    service_id  BIGINT NOT NULL REFERENCES mp_services(id) ON DELETE CASCADE,
    payload_enc TEXT NOT NULL,
    payload_fp  TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'free',   -- free|reserved|sold|removed
    order_id    BIGINT,
    reserved_until TIMESTAMPTZ,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    sold_at     TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS mp_stock_service_status_idx ON mp_stock_items(service_id, status);
CREATE INDEX IF NOT EXISTS mp_stock_order_idx ON mp_stock_items(order_id);
-- Одна и та же позиция не лежит на складе услуги дважды, пока не продана/не снята.
CREATE UNIQUE INDEX IF NOT EXISTS mp_stock_fp_live_uniq
    ON mp_stock_items(service_id, payload_fp) WHERE status IN ('free', 'reserved');

-- Заказ. Деньги держит площадка до release_at (выдача + окно спора).
CREATE TABLE IF NOT EXISTS mp_orders (
    id              BIGSERIAL PRIMARY KEY,
    buyer_id        BIGINT NOT NULL,
    service_id      BIGINT NOT NULL REFERENCES mp_services(id),
    provider_id     BIGINT NOT NULL REFERENCES mp_providers(id),
    title           TEXT NOT NULL DEFAULT '',
    qty             INT NOT NULL DEFAULT 1,
    delivery_mode   TEXT NOT NULL DEFAULT 'manual',
    unit_price_cents BIGINT NOT NULL DEFAULT 0,
    provider_cents  BIGINT NOT NULL DEFAULT 0,   -- получит поставщик
    platform_cents  BIGINT NOT NULL DEFAULT 0,   -- комиссия площадки
    total_cents     BIGINT NOT NULL DEFAULT 0,   -- платит покупатель
    currency        TEXT NOT NULL DEFAULT 'USD',
    pay_method      TEXT NOT NULL DEFAULT 'stars', -- stars|credit|test
    checkout_ref    TEXT NOT NULL DEFAULT '',    -- одна оплата на всю корзину
    params          JSONB NOT NULL DEFAULT '{}'::jsonb, -- ответы покупателя на поля услуги
    pay_amount      BIGINT NOT NULL DEFAULT 0,   -- в звёздах для stars
    pay_ref         TEXT NOT NULL UNIQUE,
    charge_id       TEXT NOT NULL DEFAULT '',
    status          TEXT NOT NULL DEFAULT 'awaiting_payment',
        -- awaiting_payment|paid|in_work|delivered|completed|disputed|refunded|cancelled|expired
    buyer_note      TEXT NOT NULL DEFAULT '',
    delivery_enc    TEXT NOT NULL DEFAULT '',    -- ручная выдача (token_vault)
    dispute_reason  TEXT NOT NULL DEFAULT '',
    resolution      TEXT NOT NULL DEFAULT '',    -- refund|release + кто решил
    expires_at      TIMESTAMPTZ,
    paid_at         TIMESTAMPTZ,
    delivered_at    TIMESTAMPTZ,
    release_at      TIMESTAMPTZ,
    completed_at    TIMESTAMPTZ,
    buyer_seen_at    TIMESTAMPTZ,              -- для счётчика непрочитанного
    provider_seen_at TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS mp_orders_checkout_idx ON mp_orders(checkout_ref);
CREATE INDEX IF NOT EXISTS mp_orders_charge_idx ON mp_orders(charge_id) WHERE charge_id <> '';
CREATE INDEX IF NOT EXISTS mp_orders_buyer_idx ON mp_orders(buyer_id, created_at DESC);
CREATE INDEX IF NOT EXISTS mp_orders_provider_idx ON mp_orders(provider_id, created_at DESC);
CREATE INDEX IF NOT EXISTS mp_orders_status_idx ON mp_orders(status);

-- Переписка внутри заказа (покупатель ↔ поставщик, площадка в споре).
CREATE TABLE IF NOT EXISTS mp_order_messages (
    id         BIGSERIAL PRIMARY KEY,
    order_id   BIGINT NOT NULL REFERENCES mp_orders(id) ON DELETE CASCADE,
    author_id  BIGINT,
    role       TEXT NOT NULL,                 -- buyer|provider|admin|system
    body       TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS mp_order_messages_order_idx ON mp_order_messages(order_id, id);

-- Отзыв: один на заказ, только после завершения.
CREATE TABLE IF NOT EXISTS mp_reviews (
    order_id    BIGINT PRIMARY KEY REFERENCES mp_orders(id) ON DELETE CASCADE,
    buyer_id    BIGINT NOT NULL,
    service_id  BIGINT NOT NULL,
    provider_id BIGINT NOT NULL,
    rating      INT NOT NULL CHECK (rating BETWEEN 1 AND 5),
    body        TEXT NOT NULL DEFAULT '',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS mp_reviews_service_idx ON mp_reviews(service_id, created_at DESC);

-- Заявки поставщика на выплату. Платит владелец площадки сам, здесь только учёт.
CREATE TABLE IF NOT EXISTS mp_payouts (
    id           BIGSERIAL PRIMARY KEY,
    provider_id  BIGINT NOT NULL REFERENCES mp_providers(id),
    amount_cents BIGINT NOT NULL CHECK (amount_cents > 0),
    method       TEXT NOT NULL DEFAULT 'usdt_trc20',
    wallet       TEXT NOT NULL DEFAULT '',
    status       TEXT NOT NULL DEFAULT 'pending',   -- pending|paid|rejected
    admin_note   TEXT NOT NULL DEFAULT '',
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    processed_at TIMESTAMPTZ,
    processed_by BIGINT
);
CREATE INDEX IF NOT EXISTS mp_payouts_provider_idx ON mp_payouts(provider_id, created_at DESC);
CREATE INDEX IF NOT EXISTS mp_payouts_status_idx ON mp_payouts(status);

-- Избранное покупателя.
CREATE TABLE IF NOT EXISTS mp_favorites (
    user_id    BIGINT NOT NULL,
    service_id BIGINT NOT NULL REFERENCES mp_services(id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, service_id)
);

-- Баланс покупателя в магазине. Telegram возвращает звёзды только целым
-- платежом, поэтому возврат одного заказа из оплаченной разом корзины ложится
-- сюда, и им оплачивается следующая покупка.
CREATE TABLE IF NOT EXISTS mp_credits (
    user_id    BIGINT PRIMARY KEY,
    cents      BIGINT NOT NULL DEFAULT 0 CHECK (cents >= 0),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
