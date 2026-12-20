-- One accepted preview may create at most one farm job.
ALTER TABLE farm_create_jobs ADD COLUMN IF NOT EXISTS review_id text;
CREATE UNIQUE INDEX IF NOT EXISTS uq_farm_job_review
    ON farm_create_jobs (owner_id, review_id) WHERE review_id IS NOT NULL;
