-- schema_v467: после покупки (services/crm_aftercare): что уже показано владельцу.
-- kind: check — спросить, как покупка; review — попросить отзыв;
-- unhappy — сигнал о недовольном тоне. ref — дата покупки или метка
-- сообщения клиента: одна подсказка на событие.
CREATE TABLE IF NOT EXISTS crm_aftercare_marks (
    owner_id   BIGINT NOT NULL,
    contact_id UUID   NOT NULL,
    kind       TEXT   NOT NULL CHECK (kind IN ('check', 'review', 'unhappy')),
    ref        TEXT   NOT NULL,
    quote      TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (owner_id, contact_id, kind, ref)
);
CREATE INDEX IF NOT EXISTS crm_aftercare_marks_recent
    ON crm_aftercare_marks (owner_id, kind, created_at);

-- Мгновенное сообщение о недовольном клиенте; выключается кнопкой в нём.
ALTER TABLE crm_settings ADD COLUMN IF NOT EXISTS unhappy_alert BOOLEAN NOT NULL DEFAULT TRUE;
