-- Fence account-health evidence from a check using an earlier row state.
-- The opaque revision changes for identity, deliberate activation/protection
-- changes or replacement health evidence. Lease heartbeats and auxiliary
-- profile measurements deliberately do not invalidate the check.
ALTER TABLE tg_accounts
    ADD COLUMN IF NOT EXISTS health_state_revision BIGINT NOT NULL DEFAULT 0;

CREATE OR REPLACE FUNCTION _advance_account_health_state_revision()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (NEW.owner_id, NEW.tg_user_id, NEW.session_str, NEW.session_fp, NEW.api_id,
        NEW.is_active, NEW.acc_status, NEW.status_reason, NEW.status_checked_at,
        NEW.proxy_id, NEW.shield_paused_until, NEW.cooldown_until)
       IS DISTINCT FROM
       (OLD.owner_id, OLD.tg_user_id, OLD.session_str, OLD.session_fp, OLD.api_id,
        OLD.is_active, OLD.acc_status, OLD.status_reason, OLD.status_checked_at,
        OLD.proxy_id, OLD.shield_paused_until, OLD.cooldown_until) THEN
        NEW.health_state_revision := OLD.health_state_revision + 1;
    ELSE
        NEW.health_state_revision := OLD.health_state_revision;
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_advance_account_health_state_revision ON tg_accounts;
CREATE TRIGGER trg_advance_account_health_state_revision
BEFORE UPDATE OF owner_id, tg_user_id, session_str, session_fp, api_id, is_active,
    acc_status, status_reason, status_checked_at, proxy_id, shield_paused_until,
    cooldown_until, health_state_revision
ON tg_accounts FOR EACH ROW
EXECUTE FUNCTION _advance_account_health_state_revision();
