-- A/B-варианты текста рассылки: какой именно вариант ушёл этому человеку.
-- Без этой колонки сравнивать варианты не по чему: журнал знал только факт
-- отправки. NULL — отправка до появления вариантов либо кампания с одним
-- текстом; в сравнении такие строки идут как вариант A.
ALTER TABLE dm_campaign_log ADD COLUMN IF NOT EXISTS variant SMALLINT;

CREATE INDEX IF NOT EXISTS idx_dm_log_variant
    ON dm_campaign_log (campaign_id, variant)
    WHERE status = 'sent';
