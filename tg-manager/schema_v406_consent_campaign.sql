-- v406: кампания-приглашение по базе согласий.
--
-- Тем, кто запускал бота владельца и есть в базе согласий (consent_contacts),
-- бот рассылает ссылку-заявку в целевой канал/группу; заявку по ЭТОЙ ссылке
-- от человека из базы бот одобряет сам. Заявки по другим ссылкам и от людей
-- не из базы идут обычным путём — владельцу на решение.
CREATE TABLE IF NOT EXISTS consent_campaigns (
    id            BIGSERIAL   PRIMARY KEY,
    owner_id      BIGINT      NOT NULL,
    chat_id       BIGINT      NOT NULL,
    chat_title    TEXT,
    link_bot_id   BIGINT      NOT NULL,
    invite_link   TEXT        NOT NULL,
    message_text  TEXT        NOT NULL,
    op_ids        JSONB       NOT NULL DEFAULT '[]'::jsonb,
    recipients    INTEGER     NOT NULL DEFAULT 0,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_consent_campaigns_link
    ON consent_campaigns(invite_link);
CREATE INDEX IF NOT EXISTS idx_consent_campaigns_owner
    ON consent_campaigns(owner_id, created_at DESC);

-- Кому приглашение уже назначено. Отметка ставится ДО постановки рассылки и
-- уникальна на (владелец, чат, человек): второй запуск в тот же чат этого
-- человека не возьмёт, даже если два запуска идут одновременно.
CREATE TABLE IF NOT EXISTS consent_campaign_recipients (
    campaign_id   BIGINT      NOT NULL REFERENCES consent_campaigns(id) ON DELETE CASCADE,
    owner_id      BIGINT      NOT NULL,
    chat_id       BIGINT      NOT NULL,
    user_id       BIGINT      NOT NULL,
    bot_id        BIGINT      NOT NULL,
    PRIMARY KEY (owner_id, chat_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_consent_campaign_recipients_campaign
    ON consent_campaign_recipients(campaign_id);

-- Кто вступил по ссылке кампании (заявка одобрена автоматически).
CREATE TABLE IF NOT EXISTS consent_campaign_joins (
    campaign_id   BIGINT      NOT NULL REFERENCES consent_campaigns(id) ON DELETE CASCADE,
    user_id       BIGINT      NOT NULL,
    approved_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (campaign_id, user_id)
);
