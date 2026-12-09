-- v428: проверка ресурсов видит ВСЕ ограничения Telegram, а не только полную
-- блокировку канала (v404).
--
-- tg_partial_reason — канал ограничен только на отдельных платформах (например,
-- не открывается в iOS). Для остальных он работает, из работы его не убираем,
-- но владелец должен это видеть: раньше сверка распознавала такой случай и
-- молча выбрасывала.
-- tg_search_hidden_at — публичный канал резолвится по ссылке, но не находится
-- в глобальном поиске (теневой бан). Ставит плановая проверка ограничений.
ALTER TABLE managed_channels
    ADD COLUMN IF NOT EXISTS tg_partial_reason   TEXT,
    ADD COLUMN IF NOT EXISTS tg_search_hidden_at TIMESTAMPTZ;

-- Бот, заблокированный Telegram (флаг restricted на самом боте — «нарушал
-- правила»), при этом его токен может быть жив: getMe по токену этого не
-- видит. Ставит плановая проверка ограничений, снимает она же.
ALTER TABLE managed_bots
    ADD COLUMN IF NOT EXISTS tg_blocked_at   TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS tg_block_reason TEXT;
