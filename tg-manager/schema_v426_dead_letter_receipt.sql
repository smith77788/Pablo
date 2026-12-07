-- NULL for all historical rows. Only an exhausted recovery close sets a due
-- time; a terminal operation with a missing result is not enough provenance.
ALTER TABLE operation_queue
    ADD COLUMN IF NOT EXISTS dead_letter_receipt_due_at TIMESTAMPTZ;

-- There is deliberately no pending-receipt scan index in this phase:
-- no writer or sweeper is enabled, and CREATE INDEX would extend the
-- migration's exclusive queue lock across an unnecessary table scan.

-- Mixed releases may still have an older retry or copy handler. Enforce
-- admission at INSERT even if that handler does not know the marker yet.
-- Lock only the exact owned source. A retry is optional; if it cannot
-- observe a stable source right now, refuse admission without waiting.
CREATE OR REPLACE FUNCTION _lock_dead_letter_receipt_source(
    source_id INTEGER, source_owner BIGINT, source_type TEXT
)
RETURNS BOOLEAN LANGUAGE plpgsql AS $$
DECLARE
    pending_receipt BOOLEAN;
BEGIN
    SELECT status='failed' AND dead_letter_receipt_due_at IS NOT NULL AND result IS NULL
      INTO pending_receipt
      FROM operation_queue
     WHERE id=source_id AND owner_id=source_owner
       AND (source_type IS NULL OR op_type=source_type)
       FOR SHARE NOWAIT;
    RETURN pending_receipt;
EXCEPTION WHEN lock_not_available THEN
    RAISE EXCEPTION USING ERRCODE='55P03',
        CONSTRAINT='operation_queue_dead_letter_source_busy',
        MESSAGE='Operation receipt source is temporarily busy; retry not admitted';
END;
$$;

CREATE OR REPLACE FUNCTION _guard_operation_dead_letter_receipt()
RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    source_id INTEGER;
BEGIN
    FOR source_id IN
        SELECT DISTINCT canonical.id
        FROM (
            SELECT CASE WHEN v ~ '^[1-9][0-9]{0,9}$'
                        THEN CASE WHEN v::BIGINT <= 2147483647 THEN v::INTEGER END
                   END AS id
            FROM (VALUES (NEW.params->>'retry_of_op'), (NEW.params->>'cloned_from_op')) s(v)
        ) canonical
        WHERE canonical.id IS NOT NULL
        ORDER BY canonical.id
    LOOP
        -- A marker write is a NO KEY UPDATE: KEY SHARE would let it race.
        -- Lock an exact owned source before inspecting the marker; don't
        -- filter by marker in WHERE or the older version can race its creation.
        IF _lock_dead_letter_receipt_source(source_id, NEW.owner_id, NULL) IS TRUE THEN
            RAISE EXCEPTION USING ERRCODE='23514',
                CONSTRAINT='operation_queue_dead_letter_receipt_ready',
                MESSAGE='Operation receipt is pending; retry or copy not admitted';
        END IF;
    END LOOP;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_guard_operation_dead_letter_receipt ON operation_queue;
CREATE TRIGGER trg_guard_operation_dead_letter_receipt
BEFORE INSERT ON operation_queue
FOR EACH ROW
WHEN (NEW.params ? 'retry_of_op' OR NEW.params ? 'cloned_from_op')
EXECUTE FUNCTION _guard_operation_dead_letter_receipt();
