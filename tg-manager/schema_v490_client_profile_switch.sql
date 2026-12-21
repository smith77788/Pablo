-- schema_v490: профиль клиента включает владелец на своём боте-продавце
-- (services/client_profile, экран «Сделки на автопилоте»). Выключено по умолчанию.
ALTER TABLE bot_sales_personas
    ADD COLUMN IF NOT EXISTS client_profile_enabled BOOLEAN NOT NULL DEFAULT FALSE;
-- Предложение сохранить данные — один раз на клиента.
ALTER TABLE client_profiles ADD COLUMN IF NOT EXISTS offered_at TIMESTAMPTZ;
