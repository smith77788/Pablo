-- schema_v534: итоги ответов менеджера продаж на подключённом аккаунте (S1, A3).
--
-- Менеджер на аккаунте отвечает из слушателя, мимо очереди операций: ответ
-- на входящее не должен ждать слота исполнителя. Раньше несостоявшийся ответ
-- (нет подключения, пауза Telegram, карантин, потолок ответов в час, отказ
-- отправки) оставлял только строку в логе процесса — владелец не знал, что
-- клиенту не ответили. Итоги копятся по дню: строка на аккаунт, день, статус
-- и код итога со счётчиком, поэтому таблица не растёт с каждым ответом.
CREATE TABLE IF NOT EXISTS account_sales_outcomes (
    owner_id     BIGINT      NOT NULL,
    account_id   BIGINT      NOT NULL,
    day          DATE        NOT NULL DEFAULT CURRENT_DATE,
    status       TEXT        NOT NULL,          -- ok | error
    code         TEXT        NOT NULL,          -- services/outcome_codes
    n            INT         NOT NULL DEFAULT 1,
    last_reason  TEXT,                          -- по-русски: почему клиенту не ответили
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (owner_id, account_id, day, status, code)
);

CREATE INDEX IF NOT EXISTS idx_account_sales_outcomes_owner_day
    ON account_sales_outcomes(owner_id, day);
