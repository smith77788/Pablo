-- schema_v427: предохранитель темпа аккаунтов (services/pace_guard.py).
--
-- Опрос владельца (01.12.2026): «частые баны при операциях», «нет защиты от
-- слишком частых действий», «не видно состояния аккаунта». Суточный бюджет
-- (account_budget) был один на всю платформу, без счёта в час, без минимального
-- интервала и без разбивки по видам действий, а у инвайтов и ЛС его не было
-- вовсе. Предохранитель стоит на двери к Telegram (account_manager), то есть
-- на КАЖДОМ запросе любого пути, и держит три лимита на аккаунт по виду
-- действия: минимальный интервал, потолок в час и потолок в сутки.

-- Политика владельца: профиль и правки поверх него по видам действий.
-- overrides: {"invite": {"min_interval_s": 40, "per_hour": 15, "per_day": 40}, ...}
CREATE TABLE IF NOT EXISTS account_pace_policy (
    owner_id    BIGINT PRIMARY KEY,
    preset      TEXT NOT NULL DEFAULT 'balanced',
    overrides   JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Действия, которые предохранитель пропустил к Telegram. Окна лимитов живут в
-- памяти процесса (дверь синхронна и без пула), а эта таблица делает их общими
-- для процессов и переживающими деплой: каждый процесс пишет свои строки и
-- дочитывает чужие. Хвост старше двух суток чистит тот же цикл.
CREATE TABLE IF NOT EXISTS account_pace_events (
    id          BIGSERIAL PRIMARY KEY,
    account_id  BIGINT NOT NULL,
    kind        TEXT NOT NULL,
    at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    worker_id   TEXT
);
CREATE INDEX IF NOT EXISTS idx_account_pace_events_at
    ON account_pace_events (at);
CREATE INDEX IF NOT EXISTS idx_account_pace_events_acc_at
    ON account_pace_events (account_id, at);
