-- schema_v695: у простой сделки появляется напоминание.
--
-- Напоминание жило только у карточки клиента (contact_crm.next_reminder_at) и
-- приходило владельцу сообщением в срок (services/crm_reminders.py). У простой
-- сделки (crm_deals) его не было вовсе: доска показывала «⏳ 21 дн. без
-- движения» и предлагала написать, но назначить возврат к сделке было нечем —
-- продавец держал это в голове или заводил обещание не на том объекте.
--
-- Колонки те же, что у карточки клиента, и смысл тот же: срок, текст и
-- отметка отправки. Отметка отдельная, потому что перенос срока «взводит»
-- напоминание заново условием reminder_sent_at < next_reminder_at.
ALTER TABLE crm_deals
    ADD COLUMN IF NOT EXISTS next_reminder_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS next_reminder_text TEXT,
    ADD COLUMN IF NOT EXISTS reminder_sent_at TIMESTAMPTZ;

-- Выборка «кому пора» идёт по сроку и только по невыполненным: индекс частичный.
CREATE INDEX IF NOT EXISTS idx_crm_deals_reminder
    ON crm_deals (next_reminder_at)
    WHERE next_reminder_at IS NOT NULL;
