-- Phase A only: additive bridge for mixed old/new workers, disabled by schema.
-- A later, separately gated release must prove old calculators were drained.
CREATE TABLE IF NOT EXISTS public.trust_protective_pause_gate (
    id smallint PRIMARY KEY CHECK (id = 1),
    enabled_since timestamptz,
    CONSTRAINT trust_protective_pause_gate_phase_a_off CHECK (enabled_since IS NULL)
);

INSERT INTO public.trust_protective_pause_gate(id) VALUES (1) ON CONFLICT DO NOTHING;

CREATE OR REPLACE FUNCTION public.tg_accounts_fence_trust_neutral_pause() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    epoch timestamptz;
BEGIN
    -- Untyped writes and cleared markers never contend on the optional gate.
    IF NEW.trust_neutral_pause_at IS NULL
       OR NEW.trust_neutral_pause_at IS NOT DISTINCT FROM OLD.trust_neutral_pause_at THEN
        NEW.trust_neutral_pause_at := NULL;
        RETURN NEW;
    END IF;
    BEGIN
        SELECT enabled_since INTO epoch
        FROM public.trust_protective_pause_gate WHERE id=1 FOR SHARE NOWAIT;
    EXCEPTION WHEN lock_not_available THEN
        epoch := NULL; -- preserve the real wait, omit only the optional marker
    END;
    IF epoch IS NULL OR NEW.trust_neutral_pause_at < epoch THEN
        NEW.trust_neutral_pause_at := NULL;
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS tg_accounts_clear_trust_neutral_pause ON public.tg_accounts;
CREATE TRIGGER tg_accounts_clear_trust_neutral_pause
BEFORE UPDATE OF cooldown_until ON public.tg_accounts
FOR EACH ROW EXECUTE FUNCTION public.tg_accounts_fence_trust_neutral_pause();
