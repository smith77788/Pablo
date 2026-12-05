-- Reserve a request key and complete it in the same transaction as workspace
-- and owner membership creation. A deleted workspace leaves a receipt so a
-- delayed retry cannot resurrect it.
CREATE TABLE IF NOT EXISTS workspace_create_receipts (
    owner_id BIGINT NOT NULL REFERENCES platform_users(user_id) ON DELETE CASCADE,
    request_id UUID NOT NULL,
    payload_sha256 TEXT NOT NULL,
    workspace_id BIGINT REFERENCES workspaces(id) ON DELETE SET NULL,
    PRIMARY KEY (owner_id, request_id)
);
CREATE INDEX IF NOT EXISTS idx_workspace_create_receipts_workspace
    ON workspace_create_receipts(workspace_id) WHERE workspace_id IS NOT NULL;
