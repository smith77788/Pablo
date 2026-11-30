-- Карточки Instagram остаются отдельно от Telegram-контактов.
ALTER TABLE instagram_threads ADD COLUMN IF NOT EXISTS followup_at TIMESTAMPTZ;
ALTER TABLE instagram_threads ADD COLUMN IF NOT EXISTS priority TEXT NOT NULL DEFAULT 'normal'
    CHECK (priority IN ('low','normal','high'));
CREATE INDEX IF NOT EXISTS instagram_threads_followup
    ON instagram_threads(owner_id,followup_at,id) WHERE followup_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS instagram_threads_tags ON instagram_threads USING GIN(tags);

CREATE TABLE IF NOT EXISTS instagram_crm_activity (
    id BIGSERIAL PRIMARY KEY,
    owner_id BIGINT NOT NULL,
    thread_id BIGINT NOT NULL,
    actor_id BIGINT NOT NULL,
    changes JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY(owner_id,thread_id) REFERENCES instagram_threads(owner_id,id)
);
CREATE INDEX IF NOT EXISTS instagram_crm_activity_thread
    ON instagram_crm_activity(owner_id,thread_id,id DESC);

CREATE OR REPLACE FUNCTION instagram_record_crm_activity() RETURNS TRIGGER AS $$
DECLARE
    previous JSONB;
    current_value JSONB := to_jsonb(NEW);
    changed JSONB := '{}'::jsonb;
    field_name TEXT;
BEGIN
    IF TG_OP = 'INSERT' THEN
        changed := jsonb_build_object('created',jsonb_build_object('before',NULL,'after',true));
    ELSE
        previous := to_jsonb(OLD);
        FOREACH field_name IN ARRAY ARRAY['stage','tags','note','opted_out','followup_at','priority','peer_name'] LOOP
            IF previous->field_name IS DISTINCT FROM current_value->field_name THEN
                changed := changed || jsonb_build_object(field_name,jsonb_build_object(
                    'before',previous->field_name,'after',current_value->field_name));
            END IF;
        END LOOP;
    END IF;
    IF changed <> '{}'::jsonb THEN
        INSERT INTO instagram_crm_activity(owner_id,thread_id,actor_id,changes)
        VALUES(NEW.owner_id,NEW.id,NEW.owner_id,changed);
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS instagram_crm_activity_capture ON instagram_threads;
CREATE TRIGGER instagram_crm_activity_capture AFTER INSERT OR UPDATE ON instagram_threads
    FOR EACH ROW EXECUTE FUNCTION instagram_record_crm_activity();

CREATE OR REPLACE FUNCTION instagram_protect_crm_activity() RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION 'Instagram CRM activity is append-only';
END;
$$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS instagram_crm_activity_immutable ON instagram_crm_activity;
CREATE TRIGGER instagram_crm_activity_immutable BEFORE UPDATE OR DELETE ON instagram_crm_activity
    FOR EACH ROW EXECUTE FUNCTION instagram_protect_crm_activity();
