-- The changed rows and the result for a request key commit together. The
-- receipt stores only a digest and counts, not contact identifiers or values.
CREATE TABLE IF NOT EXISTS bulk_contact_receipts (
    owner_id BIGINT NOT NULL REFERENCES platform_users(user_id) ON DELETE CASCADE,
    request_id UUID NOT NULL,
    payload_sha256 TEXT NOT NULL,
    result JSONB,
    PRIMARY KEY(owner_id, request_id)
);
