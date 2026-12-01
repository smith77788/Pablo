-- Курсоры Meta и снимки необработанных страниц шифруются: URL next не сохраняем.
CREATE TABLE IF NOT EXISTS instagram_sync_state (
    owner_id BIGINT NOT NULL,
    account_id BIGINT NOT NULL,
    cursor_enc TEXT NOT NULL,
    finished_cycle BOOLEAN NOT NULL DEFAULT FALSE,
    last_sync_at TIMESTAMPTZ,
    last_op_id BIGINT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (owner_id, account_id),
    FOREIGN KEY (owner_id, account_id) REFERENCES instagram_accounts(owner_id, id)
);

CREATE TABLE IF NOT EXISTS instagram_sync_runs (
    op_id BIGINT PRIMARY KEY,
    owner_id BIGINT NOT NULL,
    account_id BIGINT NOT NULL,
    imported INTEGER NOT NULL DEFAULT 0,
    existing INTEGER NOT NULL DEFAULT 0,
    skipped INTEGER NOT NULL DEFAULT 0,
    errors INTEGER NOT NULL DEFAULT 0,
    conversations INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'running',
    summary TEXT NOT NULL DEFAULT '',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY (owner_id, account_id) REFERENCES instagram_accounts(owner_id, id)
);

-- Повтор HTTP с тем же request_id возвращает тот же запуск даже после его
-- завершения; в том числе если запрос был объединён с уже активным запуском.
CREATE TABLE IF NOT EXISTS instagram_sync_requests (
    owner_id BIGINT NOT NULL,
    request_id TEXT NOT NULL,
    account_id BIGINT NOT NULL,
    op_id BIGINT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY(owner_id,request_id),
    FOREIGN KEY(owner_id,account_id) REFERENCES instagram_accounts(owner_id,id)
);
