-- Community Builder: автосоздание группы сообщества через аккаунт владельца
-- (op_worker._exec_community_create_group).
--
-- Создание супергруппы через аккаунт владельца необратимо, а id появляется
-- только вместе с группой — отметить ДО вызова нельзя. Поэтому отметка — одна
-- строка на операцию: 'creating' занимается ДО RPC, после успеха в неё
-- вписывается tg_chat_id. Строка 'creating' без chat_id означает обрыв между
-- вызовом и записью: была ли создана группа — неизвестно, и повтор её НЕ
-- создаёт (потерянная группа дешевле второй, брошенной). Такую операцию
-- владелец видит как «прервана» и запускает заново сам.
--
-- Только CREATE ... IF NOT EXISTS, идемпотентно.

CREATE TABLE IF NOT EXISTS cb_create_receipts (
    op_id         BIGINT PRIMARY KEY,
    owner_id      BIGINT NOT NULL,
    account_id    BIGINT,
    title         TEXT NOT NULL DEFAULT '',
    status        TEXT NOT NULL DEFAULT 'creating'
                  CHECK (status IN ('creating', 'created', 'failed')),
    tg_chat_id    BIGINT,
    community_id  BIGINT,
    error         TEXT NOT NULL DEFAULT '',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_cb_create_receipts_owner ON cb_create_receipts(owner_id, created_at DESC);
