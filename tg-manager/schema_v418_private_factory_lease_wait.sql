-- Optimization only: operation_queue keeps the authoritative fallback deadline.
CREATE TABLE IF NOT EXISTS private_factory_lease_wait (
    op_id BIGINT PRIMARY KEY REFERENCES operation_queue(id) ON DELETE CASCADE,
    owner_id BIGINT NOT NULL,
    wake_deadline TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_private_factory_lease_wait_deadline
    ON private_factory_lease_wait(wake_deadline, op_id);
