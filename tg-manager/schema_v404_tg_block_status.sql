-- v404: блокировка каналов Telegram видна системе.
--
-- Заблокированный Telegram канал («Этот канал недоступен, так как нарушал
-- правила Telegram») отвечает на GetFullChannel — его карточка приходит, только
-- с флагом restricted и причиной restriction_reason. Сверка этот флаг не
-- читала, и такой канал считался живым: в него шли автопосты и рассылки.
--
-- tg_blocked_at — когда сверка увидела блокировку (NULL — не заблокирован).
-- Это отдельное состояние, не «пауза владельца» и не временная сетевая ошибка:
-- ставится только по ответу Telegram о самом канале и снимается сверкой, когда
-- Telegram блокировку убрал. Строка канала остаётся — данные и история целы.
ALTER TABLE managed_channels
    ADD COLUMN IF NOT EXISTS tg_blocked_at   TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS tg_block_reason TEXT,
    -- Замена заблокированного канала (по кнопке владельца): channel_id нового
    -- канала, которому переданы название, описание и ведение. NULL — не заменён.
    ADD COLUMN IF NOT EXISTS tg_replaced_by  BIGINT;

CREATE INDEX IF NOT EXISTS idx_managed_channels_tg_blocked
    ON managed_channels(owner_id, tg_blocked_at) WHERE tg_blocked_at IS NOT NULL;

-- Волны: когда за короткое окно падает сразу много ресурсов владельца, это
-- волна банов или сбой Telegram. Строка на каждое сводное уведомление — по ней
-- решается, сообщать ли снова, и её же показывает экран «Каналы и боты».
CREATE TABLE IF NOT EXISTS tg_block_waves (
    id               BIGSERIAL PRIMARY KEY,
    owner_id         BIGINT      NOT NULL,
    detected_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    blocked_channels INTEGER     NOT NULL DEFAULT 0,
    lost_channels    INTEGER     NOT NULL DEFAULT 0,
    dead_bots        INTEGER     NOT NULL DEFAULT 0,
    total            INTEGER     NOT NULL DEFAULT 0,
    names            JSONB       NOT NULL DEFAULT '[]'::jsonb
);
CREATE INDEX IF NOT EXISTS idx_tg_block_waves_owner
    ON tg_block_waves(owner_id, detected_at DESC);
