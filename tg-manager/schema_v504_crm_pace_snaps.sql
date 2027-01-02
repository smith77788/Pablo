-- schema_v504: прогноз месяца для проверки точности (services/crm_pace).
-- Одна оценка на владельца, месяц и валюту: первая, сделанная с 14-го числа.
-- В начале следующего месяца недельная сводка сравнивает её с фактом.
CREATE TABLE IF NOT EXISTS crm_pace_snaps (
    owner_id    BIGINT NOT NULL,
    month       DATE   NOT NULL,
    currency    TEXT   NOT NULL DEFAULT '',
    estimate    BIGINT NOT NULL,
    made_day    INT    NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (owner_id, month, currency)
);
