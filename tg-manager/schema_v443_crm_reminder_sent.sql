-- schema_v443: доставка напоминаний CRM владельцу.
--
-- Напоминание из карточки клиента ложилось в contact_crm.next_reminder_at, но
-- сообщения в срок не уходило никому: его показывал только экран, если его
-- открыть. reminder_sent_at — когда напоминание отправлено. Цикл
-- services/crm_reminders.py берёт строки, где срок наступил, а отправки ещё не
-- было ПОСЛЕ этого срока (перенос напоминания на позже снова его «взводит»).
ALTER TABLE contact_crm ADD COLUMN IF NOT EXISTS reminder_sent_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS idx_contact_crm_reminder_due
    ON contact_crm (next_reminder_at)
    WHERE next_reminder_at IS NOT NULL;
