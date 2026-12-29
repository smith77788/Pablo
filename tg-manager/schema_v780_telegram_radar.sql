-- schema_v780: Telegram Behavior Radar — сводки о поведении Telegram для канала сообщества.
--
-- Одна строка — одна сводка за одно окно наблюдения. Жизненный цикл:
--   draft → pending_approval → publishing → published
--                            ↘ rejected
--   publishing → publish_failed (Telegram отказал, можно опубликовать снова)
--   publishing → publish_unknown (ответа не было: повторять вслепую нельзя,
--                                 решает админ — services/telegram_radar)
--   skipped — данных мало, сводку не пишем (чтобы цикл не пытался каждые 10 минут).
--
-- Защита от дублей — уникальный ключ окна (kind, period_end, trigger): рестарт
-- контейнера посреди прохода не создаст вторую сводку за то же окно, а переходы
-- статусов идут условным UPDATE (claim) до внешнего действия.
--
-- Текст готовит конвейер из четырёх агентов (Детектив → Стратег → Редактор ⇄
-- Критик); snapshot — обезличенный TelegramBehaviorShiftSnapshot (без id, номеров и
-- текстов), он же источник всех цифр поста.
CREATE TABLE IF NOT EXISTS telegram_radar_posts (
    id                    BIGSERIAL PRIMARY KEY,
    kind                  TEXT NOT NULL CHECK (kind IN ('24h', '7d')),
    trigger               TEXT NOT NULL DEFAULT 'schedule' CHECK (trigger IN ('schedule', 'manual')),
    period_start          TIMESTAMPTZ NOT NULL,
    period_end            TIMESTAMPTZ NOT NULL,
    status                TEXT NOT NULL DEFAULT 'draft' CHECK (status IN (
                              'draft', 'pending_approval', 'publishing', 'published',
                              'rejected', 'publish_failed', 'publish_unknown', 'skipped')),
    mode                  TEXT NOT NULL CHECK (mode IN ('approval_required', 'scheduled_auto')),
    snapshot              JSONB NOT NULL,
    body                  TEXT NOT NULL DEFAULT '',
    body_source           TEXT NOT NULL DEFAULT 'template' CHECK (body_source IN ('llm', 'template')),
    review_notes          TEXT,
    regen_count           INT NOT NULL DEFAULT 0,
    -- Журнал шагов конвейера агентов (services/telegram_radar_agents.StepLog):
    -- агент, действие, круг правок, мс, итог. Только счётчики и коды замечаний.
    pipeline_log          JSONB NOT NULL DEFAULT '[]'::jsonb,
    approval_messages     JSONB NOT NULL DEFAULT '[]'::jsonb,
    decided_by            BIGINT,
    decided_at            TIMESTAMPTZ,
    target_chat           TEXT,
    published_message_id  BIGINT,
    published_at          TIMESTAMPTZ,
    error                 TEXT,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (kind, period_end, trigger)
);

CREATE INDEX IF NOT EXISTS idx_telegram_radar_posts_status
    ON telegram_radar_posts (status, updated_at);
