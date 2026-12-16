-- Единая квитанция командной шины (core/commands). Одна строка на
-- (владелец, действие, номер запроса). Хранит только дайджест содержимого и
-- результат исполнителя — без секретов и без исходного содержимого.
-- 'pending' — номер занят ДО исполнения действия с внешними последствиями;
-- 'failed' — исполнение оборвалось, повтор по тому же номеру не исполняет снова.
CREATE TABLE IF NOT EXISTS action_receipts (
    owner_id BIGINT NOT NULL,
    action TEXT NOT NULL,
    request_id UUID NOT NULL,
    payload_sha256 TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'done', 'failed')),
    stage TEXT NOT NULL,
    result JSONB,
    message TEXT,
    op_id BIGINT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (owner_id, action, request_id)
);
CREATE INDEX IF NOT EXISTS idx_action_receipts_pending
    ON action_receipts(updated_at) WHERE status = 'pending';
