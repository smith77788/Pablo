-- Earlier receipts have no trusted time or action. Do not invent either when
-- upgrading: they remain usable by key but are not in chronological history.
ALTER TABLE bulk_contact_receipts
    ADD COLUMN IF NOT EXISTS operation TEXT CHECK (operation IN ('favorite', 'importance', 'rating')),
    ADD COLUMN IF NOT EXISTS completed_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_bulk_contact_receipts_recent_owner
    ON bulk_contact_receipts(owner_id, completed_at DESC, request_id DESC)
    WHERE completed_at IS NOT NULL AND result IS NOT NULL AND operation IS NOT NULL;
