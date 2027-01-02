-- Один менеджер продаж на несколько ботов и аккаунтов. Первый бот и первый
-- аккаунт остаются в bot_sales_personas.bot_id / account_id (на них опирается
-- остальной код), остальные — здесь. Ключ (kind, target_id): у бота и у
-- аккаунта по-прежнему не больше одного менеджера.
CREATE TABLE IF NOT EXISTS sales_persona_extra (
    kind         TEXT        NOT NULL CHECK (kind IN ('bot', 'account')),
    target_id    BIGINT      NOT NULL,
    persona_id   BIGINT      NOT NULL REFERENCES bot_sales_personas(id) ON DELETE CASCADE,
    owner_id     BIGINT      NOT NULL,
    listener_set BOOLEAN     NOT NULL DEFAULT FALSE,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (kind, target_id)
);
CREATE INDEX IF NOT EXISTS idx_sales_persona_extra_persona
    ON sales_persona_extra(persona_id);
