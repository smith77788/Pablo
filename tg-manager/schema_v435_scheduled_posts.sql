-- Отложенные публикации Telegram («Отправить позже») вместо входа в сессию
-- на каждый пост (services/tg_scheduled).
--
-- Ферма отлёжки: профиль задаёт, на сколько дней вперёд ставить посты в
-- отложенные (0 — как раньше, пост в момент слота). Строка farm_post_log
-- отложенного поста: scheduled=TRUE, posted_at = время выхода (в будущем, пока
-- Telegram его не выпустил), scheduled_msg_id — id в списке отложенных (после
-- выхода у поста будет другой id, поэтому msg_id у таких строк пуст).
--
-- Автопостинг: операция scheduled_fill ставит посты в отложенные по каналам;
-- каждый поставленный пост — строка channel_scheduled_posts (по ней экран
-- показывает, что и когда выйдет, а отмена снимает ещё не вышедшие).
--
-- Только ADD/CREATE, идемпотентно.

ALTER TABLE farm_profiles
    ADD COLUMN IF NOT EXISTS schedule_days SMALLINT NOT NULL DEFAULT 0
        CHECK (schedule_days BETWEEN 0 AND 60);

ALTER TABLE farm_post_log
    ADD COLUMN IF NOT EXISTS scheduled BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS scheduled_msg_id BIGINT;
CREATE INDEX IF NOT EXISTS idx_farm_post_log_scheduled_ahead
    ON farm_post_log(resource_id, slot_at) WHERE scheduled AND ok;

CREATE TABLE IF NOT EXISTS channel_scheduled_posts (
    id               BIGSERIAL PRIMARY KEY,
    owner_id         BIGINT NOT NULL,
    op_id            BIGINT,
    channel_id       BIGINT NOT NULL,
    acc_id           BIGINT NOT NULL,
    slot_at          TIMESTAMPTZ NOT NULL,
    scheduled_msg_id BIGINT,
    text_head        TEXT,
    status           TEXT NOT NULL DEFAULT 'claimed'
                     CHECK (status IN ('claimed', 'scheduled', 'failed', 'cancelled')),
    error            TEXT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (owner_id, channel_id, slot_at)
);
CREATE INDEX IF NOT EXISTS idx_channel_scheduled_posts_owner
    ON channel_scheduled_posts(owner_id, channel_id, slot_at);
CREATE INDEX IF NOT EXISTS idx_channel_scheduled_posts_op
    ON channel_scheduled_posts(op_id) WHERE op_id IS NOT NULL;
