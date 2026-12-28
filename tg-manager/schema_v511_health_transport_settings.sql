-- Worker-first startup reads the owner's saved routing settings before
-- Mini App bootstrap. The old bootstrap remains safe in either order.
ALTER TABLE public.platform_users ADD COLUMN IF NOT EXISTS settings_json TEXT;
