-- schema_v464: таймер гарантии ответа.
--
-- Клиент написал в релей бота или в Хранилище, а ответа нет дольше срока из
-- crm_settings.reply_target_min — владелец получает одно напоминание на это
-- сообщение клиента. crm_reply_nudges помнит, про какое последнее входящее
-- уже напомнили: новое сообщение того же клиента — новое напоминание.
ALTER TABLE crm_settings ADD COLUMN IF NOT EXISTS reply_nudge BOOLEAN NOT NULL DEFAULT TRUE;

CREATE TABLE IF NOT EXISTS crm_reply_nudges (
    owner_id    BIGINT NOT NULL,
    source      TEXT NOT NULL CHECK (source IN ('relay', 'vault')),
    conv_id     BIGINT NOT NULL,
    last_in_at  TIMESTAMPTZ NOT NULL,
    sent_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (owner_id, source, conv_id)
);
CREATE INDEX IF NOT EXISTS idx_crm_reply_nudges_sent ON crm_reply_nudges (sent_at);
