-- schema_v465: контрольная группа для умений CRM.
--
-- Каждое автоматическое умение CRM (первое — подсказка «клиент ждёт ответа»)
-- для части клиентов не срабатывает. crm_holdout_exposure помнит, когда
-- умение впервые могло сработать по клиенту и в какой он группе; по выигранным
-- сделкам после этого CRM считает, есть ли от умения польза.
ALTER TABLE crm_settings ADD COLUMN IF NOT EXISTS holdout_pct INT NOT NULL DEFAULT 10
    CHECK (holdout_pct BETWEEN 0 AND 30);

CREATE TABLE IF NOT EXISTS crm_holdout_exposure (
    owner_id          BIGINT NOT NULL,
    feature           TEXT NOT NULL,
    telegram_user_id  BIGINT NOT NULL,
    arm               TEXT NOT NULL CHECK (arm IN ('on', 'off')),
    first_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (owner_id, feature, telegram_user_id)
);
CREATE INDEX IF NOT EXISTS idx_crm_holdout_exposure_first ON crm_holdout_exposure (owner_id, feature, first_at);
