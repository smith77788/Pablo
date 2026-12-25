-- Durable digest admission. Existing v640 rows might already have been sent
-- by an older worker; preserve them as unresolved, never assume replay safe.
-- Retire all old digest workers before enabling a worker using these states.
ALTER TABLE notification_topic_held
    ADD COLUMN IF NOT EXISTS delivery_state TEXT NOT NULL DEFAULT 'unknown'
        CHECK (delivery_state IN ('pending', 'dispatching', 'unknown')),
    ADD COLUMN IF NOT EXISTS attempted_at TIMESTAMPTZ;
ALTER TABLE notification_topic_held
    ALTER COLUMN delivery_state SET DEFAULT 'pending';
CREATE INDEX IF NOT EXISTS notification_topic_held_pending
    ON notification_topic_held (owner_id, chat_id, topic_key, created_at)
    WHERE delivery_state = 'pending';
