-- schema_v551: правки уже созданных ресурсов из проекта Гео-сети.
-- Снимок подтверждённых правок хранится в самом подтверждении: повтор запуска
-- ставит в очередь ровно то, что видел владелец, а не пересобранное заново.
ALTER TABLE geo_project_plans ADD COLUMN IF NOT EXISTS edits JSONB NOT NULL DEFAULT '[]'::jsonb;
CREATE INDEX IF NOT EXISTS operation_queue_geo_sync
    ON operation_queue (owner_id, id DESC) WHERE op_type = 'geo_sync';
