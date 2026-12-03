-- schema_v402: карточка нового пользователя и быстрые действия из уведомления.
--
-- Уведомление «новый пользователь запустил бота / вступил / подал заявку»
-- было текстом без идентификаторов и без кнопок: отметить человека в CRM,
-- пригласить в другой ресурс или написать ему владелец мог только руками,
-- переписав ник из сообщения. Здесь — три таблицы под это.
--
-- 1. user_leads — человек, о котором владельцу пришло уведомление: кто он
--    (id, ник, имя, телефон, если он есть на нашей стороне), откуда пришёл
--    (бот/чат и тип события) и что с ним уже сделали. Кнопки уведомления
--    несут только id этой строки: callback_data ограничен 64 байтами, а
--    владелец проверяется запросом (WHERE id AND owner_id).
-- 2. lead_actions — журнал действий по лиду (CRM, приглашение, сообщение от
--    бота или от менеджера): кто, каким каналом, удалось ли, номер операции.
--    Это и честная отметка в уведомлении, и аналитика виртуального менеджера.
-- 3. virtual_managers — какой аккаунт флота владелец назначил «виртуальным
--    менеджером»: от его имени уходят личные сообщения из уведомлений.
CREATE TABLE IF NOT EXISTS user_leads (
    id              BIGSERIAL PRIMARY KEY,
    owner_id        BIGINT NOT NULL,
    tg_user_id      BIGINT NOT NULL,
    username        TEXT,
    first_name      TEXT,
    last_name       TEXT,
    language_code   TEXT,
    is_premium      BOOLEAN NOT NULL DEFAULT FALSE,
    source_kind     TEXT NOT NULL DEFAULT 'start',   -- start | join | join_request
    source_bot_id   BIGINT NOT NULL DEFAULT 0,       -- 0 — главный бот
    source_chat_id  BIGINT NOT NULL DEFAULT 0,       -- чат вступления/заявки
    source_title    TEXT NOT NULL DEFAULT '',
    contact_id      UUID,
    status          TEXT NOT NULL DEFAULT 'new',
    events          INTEGER NOT NULL DEFAULT 1,
    first_seen_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_event_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_action     TEXT,
    last_action_at  TIMESTAMPTZ,
    UNIQUE (owner_id, tg_user_id)
);
CREATE INDEX IF NOT EXISTS idx_user_leads_owner_recent
    ON user_leads (owner_id, last_event_at DESC);

CREATE TABLE IF NOT EXISTS lead_actions (
    id          BIGSERIAL PRIMARY KEY,
    owner_id    BIGINT NOT NULL,
    lead_id     BIGINT NOT NULL REFERENCES user_leads(id) ON DELETE CASCADE,
    action      TEXT NOT NULL,                 -- crm | message | invite
    via         TEXT NOT NULL DEFAULT '',      -- bot | manager | ''
    ok          BOOLEAN NOT NULL DEFAULT TRUE,
    detail      TEXT NOT NULL DEFAULT '',
    op_id       BIGINT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_lead_actions_lead ON lead_actions (lead_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_lead_actions_owner ON lead_actions (owner_id, created_at DESC);

CREATE TABLE IF NOT EXISTS virtual_managers (
    owner_id    BIGINT PRIMARY KEY,
    account_id  BIGINT NOT NULL,
    enabled     BOOLEAN NOT NULL DEFAULT TRUE,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
