-- Short-lived private evidence from the executor. Not returned by any API.
CREATE TABLE IF NOT EXISTS project_create_receipts (
    node_id BIGINT PRIMARY KEY REFERENCES network_nodes(id) ON DELETE CASCADE,
    project_id BIGINT NOT NULL,
    owner_id BIGINT NOT NULL,
    op_id BIGINT NOT NULL REFERENCES operation_queue(id) ON DELETE CASCADE,
    account_id BIGINT NOT NULL,
    target_id BIGINT NOT NULL,
    title TEXT NOT NULL,
    username TEXT,
    access_hash BIGINT NOT NULL DEFAULT 0,
    asset_type TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_project_create_receipts_op ON project_create_receipts(op_id);
