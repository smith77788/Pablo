-- Optional operator-reviewed text for newly created resources; existing jobs keep NULL.
ALTER TABLE farm_create_jobs
    ADD COLUMN IF NOT EXISTS resource_description text,
    ADD COLUMN IF NOT EXISTS resource_short_info text;
