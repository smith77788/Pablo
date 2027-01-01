-- Откуда пришли клиенты самого Infragram (services/platform_acquisition.py).
-- Строка — одно касание: человек открыл главный бот по ссылке с меткой
-- («start») или нажал кнопку оплаты тарифа с меткой («checkout»). Источник:
-- p<id поста виртуального администратора>, d<id диалога менеджера продаж>,
-- c<код кампании>. Оплаты здесь не хранятся: они в payments.
CREATE TABLE IF NOT EXISTS platform_touches (
    id          BIGSERIAL PRIMARY KEY,
    user_id     BIGINT NOT NULL,
    kind        TEXT NOT NULL CHECK (kind IN ('start', 'checkout')),
    source      TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_platform_touches_user ON platform_touches(user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_platform_touches_created ON platform_touches(created_at);
