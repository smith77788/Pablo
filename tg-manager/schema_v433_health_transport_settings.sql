-- Health workers read owner routing settings before any account connection.
-- Ensure the shared worker schema has the same column as Mini App bootstrap,
-- including when HTTP startup is delayed or has not completed.
ALTER TABLE public.platform_users ADD COLUMN IF NOT EXISTS settings_json TEXT;
