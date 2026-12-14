-- schema_v430: менеджер ведёт диалог, свои шаблоны, кнопки в сводке,
-- напоминания без потери.
--
-- 1. user_leads.replies / last_inbound_at — человек ответил менеджеру.
--    Ответ приходит в аккаунт менеджера (он слушает входящие), владельцу —
--    карточка с текстом и «Ответить»; счётчик ответов — аналитика менеджера.
-- 2. lead_templates — свои шаблоны первого сообщения владельца (до 20).
-- 3. lead_batches — состав сводки «за минуту пришли N человек». Кнопка
--    человека в сводке открывает его меню, «← Ко всем» возвращает список:
--    callback_data (64 байта) не вместит список id, поэтому он здесь.
-- 4. notification_outbox.due_at — когда отложенное напоминание ДОЛЖНО
--    прийти. Срок жизни строки (сутки) считался от постановки, и
--    напоминание «через 3 дня» после одного сбоя доставки удалялось сразу.
ALTER TABLE user_leads ADD COLUMN IF NOT EXISTS replies INTEGER NOT NULL DEFAULT 0;
ALTER TABLE user_leads ADD COLUMN IF NOT EXISTS last_inbound_at TIMESTAMPTZ;

CREATE TABLE IF NOT EXISTS lead_templates (
    id          BIGSERIAL PRIMARY KEY,
    owner_id    BIGINT NOT NULL,
    title       TEXT NOT NULL,
    body        TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_lead_templates_owner ON lead_templates (owner_id, id);

CREATE TABLE IF NOT EXISTS lead_batches (
    id          BIGSERIAL PRIMARY KEY,
    owner_id    BIGINT NOT NULL,
    lead_ids    BIGINT[] NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_lead_batches_created ON lead_batches (created_at);

ALTER TABLE notification_outbox ADD COLUMN IF NOT EXISTS due_at TIMESTAMPTZ;
