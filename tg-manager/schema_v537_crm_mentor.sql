-- schema_v537: ИИ-наставник в недельной сводке CRM (services/crm_mentor).
-- Выключается кнопкой «Без советов ИИ» под сводкой.
ALTER TABLE crm_weekly_digests ADD COLUMN IF NOT EXISTS mentor BOOLEAN NOT NULL DEFAULT TRUE;
