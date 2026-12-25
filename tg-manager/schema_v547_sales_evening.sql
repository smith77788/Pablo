-- schema_v547: вечерний итог продавца (services/sales_evening).
--
-- Одна строка на владельца: каким днём был последний итог и не выключил ли он его.
CREATE TABLE IF NOT EXISTS sales_evening (
    owner_id BIGINT PRIMARY KEY,
    sent_on  DATE,
    muted    BOOLEAN NOT NULL DEFAULT FALSE
);
