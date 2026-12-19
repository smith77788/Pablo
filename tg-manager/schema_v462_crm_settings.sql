-- schema_v462: настройки CRM владельца.
--
-- Одно место для того, что CRM не может угадать сама:
--   reply_target_min   — за сколько минут бизнес обещает отвечать клиенту
--                        (утренний план «ждут ответа», дальше — таймер);
--   minute_cost        — сколько стоит минута работы команды, в валюте
--                        minute_cost_currency (без неё «убыточные клиенты»
--                        не считаются вовсе);
--   minutes_per_reply  — сколько минут в среднем уходит на один ответ.
CREATE TABLE IF NOT EXISTS crm_settings (
    owner_id              BIGINT PRIMARY KEY,
    reply_target_min      INT NOT NULL DEFAULT 15 CHECK (reply_target_min BETWEEN 1 AND 1440),
    minute_cost           NUMERIC CHECK (minute_cost IS NULL OR minute_cost >= 0),
    minute_cost_currency  TEXT,
    minutes_per_reply     NUMERIC NOT NULL DEFAULT 2 CHECK (minutes_per_reply > 0 AND minutes_per_reply <= 120),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
