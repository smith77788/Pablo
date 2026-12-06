-- Reading a confirmed destination also serves link-only Geo drafts from older versions.
CREATE INDEX IF NOT EXISTS idx_ecosystem_global_presence_plan
    ON ecosystem_global_presence(plan_id, ecosystem_id);
