-- v800: «вернусь к этому позже» для разговора во «Входящих».
--
-- Разговор, на который владелец ещё не ответил, висел в списке ожидающих, и
-- через сутки получал значок «ждёт дольше суток». Сказать «я вернусь к этому
-- завтра» было нечем: оставались только «прочитано» (неправда: ответа не было)
-- и ответ прямо сейчас. Значок продолжал звать, и среди таких разговоров
-- терялись те, кто ждёт на самом деле.
--
-- Отложенный разговор НЕ исчезает: он уходит из «ждут ответа» до указанного
-- срока и возвращается сам, когда срок прошёл. Одна строка на (владелец,
-- собеседник) — повторное откладывание сдвигает срок.
CREATE TABLE IF NOT EXISTS inbox_snoozes (
    owner_id      BIGINT      NOT NULL,
    peer_user_id  BIGINT      NOT NULL,
    until_at      TIMESTAMPTZ NOT NULL,
    note          TEXT        NOT NULL DEFAULT '',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (owner_id, peer_user_id)
);

-- Выборка «что уже вернулось» идёт по сроку.
CREATE INDEX IF NOT EXISTS idx_inbox_snoozes_until ON inbox_snoozes(owner_id, until_at);
