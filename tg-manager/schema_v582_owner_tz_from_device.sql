-- schema_v576: часовой пояс владельца по умолчанию берётся с его устройства.
--
-- notification_settings.tz по умолчанию 'Europe/Moscow', а пояс устройства
-- мини-апп присылал только при нажатии «Сохранить» в Настройках (вход в
-- мини-апп теперь присылает пояс устройства, /api/miniapp/auth). У всех, кто
-- их не сохранял, тихие часы, сводки CRM и время в боте считались по Москве.
-- tz_auto = пояс не выбран человеком: мини-апп может поставить пояс устройства.
-- Выбор в Настройках снимает признак (services/quiet_hours.save).
ALTER TABLE notification_settings
    ADD COLUMN IF NOT EXISTS tz_auto BOOLEAN NOT NULL DEFAULT TRUE;

-- Пояс, отличный от умолчания, мог прийти только из Настроек: это выбор.
UPDATE notification_settings SET tz_auto = FALSE WHERE tz <> 'Europe/Moscow';
