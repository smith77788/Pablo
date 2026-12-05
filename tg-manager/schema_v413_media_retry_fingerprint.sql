-- Nullable digest: old links remain readable and their metadata is not rewritten.
-- The owner/date index already bounds the lookup; no media bytes are scanned.
ALTER TABLE media_uploads ADD COLUMN IF NOT EXISTS content_sha256 BYTEA;
