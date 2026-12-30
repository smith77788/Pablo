-- Итог по ответам приходит через несколько дней после конца рассылки: в момент
-- завершения отвечать ещё некому. Отметка нужна, чтобы итог ушёл РОВНО ОДИН
-- раз, даже если обходов было несколько или процессов два.
ALTER TABLE dm_campaigns ADD COLUMN IF NOT EXISTS replies_reported_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_dm_campaigns_reply_digest
    ON dm_campaigns (finished_at)
    WHERE status = 'done' AND replies_reported_at IS NULL;
