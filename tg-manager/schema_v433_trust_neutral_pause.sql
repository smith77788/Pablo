-- A locally protective pause preserves trust without changing account eligibility.
-- NULL is deliberately conservative for historical pauses and other writers.
ALTER TABLE tg_accounts ADD COLUMN IF NOT EXISTS trust_neutral_pause_at timestamptz;

CREATE OR REPLACE FUNCTION tg_accounts_clear_trust_neutral_pause() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    -- Writers that do not explicitly attest a protective pause may not
    -- inherit one, even if GREATEST leaves the same deadline in place.
    IF NEW.trust_neutral_pause_at IS NOT DISTINCT FROM OLD.trust_neutral_pause_at THEN
        NEW.trust_neutral_pause_at := NULL;
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS tg_accounts_clear_trust_neutral_pause ON tg_accounts;
CREATE TRIGGER tg_accounts_clear_trust_neutral_pause
BEFORE UPDATE OF cooldown_until ON tg_accounts
FOR EACH ROW EXECUTE FUNCTION tg_accounts_clear_trust_neutral_pause();
