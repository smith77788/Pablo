-- Переигровка проигранной продажи: правка Контролёра качества проверяется на
-- том же клиенте до того, как попасть владельцу на решение.
ALTER TABLE bot_sales_kb_candidates ADD COLUMN IF NOT EXISTS replay TEXT
    CHECK (replay IN ('win', 'fail'));
ALTER TABLE bot_sales_kb_candidates ADD COLUMN IF NOT EXISTS replay_before TEXT NOT NULL DEFAULT '';
ALTER TABLE bot_sales_kb_candidates ADD COLUMN IF NOT EXISTS replay_after TEXT NOT NULL DEFAULT '';
