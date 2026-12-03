-- schema_v403: номер нового пользователя, который отдаёт САМ Telegram.
--
-- Bot API номер не отдаёт никогда, но аккаунт флота видит его в профиле
-- человека (users.getFullUser), если тот открыл номер в настройках
-- приватности. Результат проверки кэшируется на лиде: повторный /start того
-- же человека не гоняет аккаунт в Telegram снова, а частота живых проверок
-- считается по phone_checked_at.
--   phone_state: found — номер виден; hidden — профиль прочитан, номер скрыт;
--   unresolved — ни один аккаунт человека не нашёл.
ALTER TABLE user_leads ADD COLUMN IF NOT EXISTS tg_phone TEXT;
ALTER TABLE user_leads ADD COLUMN IF NOT EXISTS phone_state TEXT;
ALTER TABLE user_leads ADD COLUMN IF NOT EXISTS phone_checked_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS idx_user_leads_phone_checked
    ON user_leads (owner_id, phone_checked_at) WHERE phone_checked_at IS NOT NULL;
