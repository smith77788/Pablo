-- Подписанные ссылки вложений содержат временные права доступа: шифруем целиком.
ALTER TABLE instagram_messages ADD COLUMN IF NOT EXISTS media_enc TEXT;
