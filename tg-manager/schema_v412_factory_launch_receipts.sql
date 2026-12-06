-- Acknowledgment is committed with the operation, never after it. Keep the
-- receipt even if the owner clears the operation from the journal.
CREATE TABLE IF NOT EXISTS factory_launch_receipts (
    owner_id BIGINT NOT NULL REFERENCES platform_users(user_id) ON DELETE CASCADE,
    request_id UUID NOT NULL,
    op_type TEXT NOT NULL CHECK (op_type IN ('bulk_create_channels', 'bot_factory')),
    payload_sha256 TEXT NOT NULL,
    op_id INTEGER REFERENCES operation_queue(id) ON DELETE SET NULL,
    resource_count INTEGER NOT NULL,
    PRIMARY KEY (owner_id, request_id)
);
CREATE INDEX IF NOT EXISTS idx_factory_launch_receipts_op
    ON factory_launch_receipts(op_id) WHERE op_id IS NOT NULL;
