-- schema_v395: долговечный итог операции — честные счётчики и состояние каждой цели.
--
-- Журнал целей (`operation_log`) живёт 30 суток и уходит вместе с операцией по
-- кнопке «Очистить» (ON DELETE CASCADE). Вместе с ним пропадала история жалоб:
-- объект, аккаунты, причина каждого отказа. Подпись аккаунта бралась из
-- `tg_accounts` при каждом показе, то есть после удаления аккаунта в истории
-- оставался голый номер.
--
-- Снимок пишется при закрытии операции (op_worker._announce_op_outcome) и
-- ПЕРЕД любой уборкой журнала/операции (db_maintenance, «Очистить»).
-- Внешних ключей на operation_queue и tg_accounts НЕТ намеренно: снимок обязан
-- пережить удаление и операции, и аккаунта, и отвязку ресурса от проекта.
-- Модель и словарь состояний — services/op_ledger.py.

CREATE TABLE IF NOT EXISTS operation_outcomes (
    op_id        BIGINT PRIMARY KEY,
    owner_id     BIGINT NOT NULL,
    op_type      TEXT NOT NULL,
    label        TEXT,
    status       TEXT NOT NULL,
    subject      TEXT,           -- объект операции как его ввёл владелец
    subject_key  TEXT,           -- он же в одной форме — для группировки по цели
    reason       TEXT,           -- причина жалобы (ключ REPORT_REASONS)
    project_id   BIGINT,
    params_view  JSONB NOT NULL DEFAULT '[]'::jsonb,  -- параметры без секретов (op_params_view.describe)
    counters     JSONB NOT NULL,                       -- op_ledger.counters()
    summary      TEXT,
    created_at   TIMESTAMPTZ,
    started_at   TIMESTAMPTZ,
    finished_at  TIMESTAMPTZ,
    snapshot_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_operation_outcomes_owner_created
    ON operation_outcomes (owner_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_operation_outcomes_owner_subject
    ON operation_outcomes (owner_id, subject_key, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_operation_outcomes_owner_type
    ON operation_outcomes (owner_id, op_type, created_at DESC);

CREATE TABLE IF NOT EXISTS operation_outcome_targets (
    op_id          BIGINT NOT NULL REFERENCES operation_outcomes(op_id) ON DELETE CASCADE,
    owner_id       BIGINT NOT NULL,
    target_key     TEXT NOT NULL,
    state          TEXT NOT NULL CHECK (state IN (
                       'pending', 'running', 'done', 'deferred', 'failed',
                       'needs_reconcile', 'cancelled_before', 'skipped')),
    admitted       BOOLEAN NOT NULL,   -- FALSE = исключена до запуска (state не читается)
    account_id     BIGINT,
    account_label  TEXT,               -- подпись аккаунта на момент снимка
    reason_code    TEXT,
    reason_text    TEXT,
    attempts       INT NOT NULL DEFAULT 0,
    last_at        TIMESTAMPTZ,
    PRIMARY KEY (op_id, target_key)
);

CREATE INDEX IF NOT EXISTS idx_operation_outcome_targets_owner_account
    ON operation_outcome_targets (owner_id, account_id);
