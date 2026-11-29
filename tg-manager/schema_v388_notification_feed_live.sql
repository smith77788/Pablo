-- schema_v388: у уведомления появляется «живая» строка — одна на дело.
--
-- РАЗРЫВ. Прогресс операции шёл отдельным уведомлением на каждый сдвиг
-- процента: владелец видел в ленте «Операция #929 — 0%», «20%», «25%»,
-- «50%», «70%», «75%» шестью строками подряд, и за ними терялось всё
-- остальное. В личке бота то же самое шло шестью сообщениями.
--
-- Живое уведомление — это ОДНА строка ленты и ОДНО сообщение в личке,
-- которые обновляются на месте. `live_key` — что именно живое («прогресс
-- операции #929»), `tg_message_id` — какое сообщение править в личке,
-- `updated_at` — когда его в последний раз тронули.
--
-- Уникальность по (owner_id, live_key) стоит в базе, а не в коде: два
-- процесса воркера могут дойти до одной операции одновременно, и тогда
-- «одна живая строка» на уровне кода разъехалась бы на две.
ALTER TABLE notification_feed ADD COLUMN IF NOT EXISTS live_key TEXT;
ALTER TABLE notification_feed ADD COLUMN IF NOT EXISTS tg_message_id BIGINT;
ALTER TABLE notification_feed ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ;

-- Частичный индекс: живых строк мало (идущие операции), а обычных —
-- месяцы истории. Уникальность нужна только там, где live_key есть.
CREATE UNIQUE INDEX IF NOT EXISTS idx_notification_feed_live
    ON notification_feed(owner_id, live_key) WHERE live_key IS NOT NULL;
