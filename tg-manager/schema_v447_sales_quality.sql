-- schema_v447: Контролёр качества бота-продавца и зависшие заказы.
--
-- Раз в сутки Контролёр качества читает закончившиеся диалоги с тревожными
-- признаками (заказ брошен, клиент недоволен, бот ответил заглушкой) и с
-- помощью ИИ находит, где потеряли продажу или ответили неверно. Каждый вывод
-- привязан к диалогу; исправление уходит Куратору знаний кандидатом
-- (источник 'quality'), в базу оно попадает только решением владельца.
CREATE TABLE IF NOT EXISTS bot_sales_qc_findings (
    id               BIGSERIAL PRIMARY KEY,
    owner_id         BIGINT NOT NULL,
    persona_id       BIGINT REFERENCES bot_sales_personas(id) ON DELETE CASCADE,
    dialog_id        BIGINT NOT NULL,
    bot_id           BIGINT NOT NULL,
    customer_chat_id BIGINT NOT NULL,
    kind             TEXT NOT NULL CHECK (kind IN ('ok', 'lost', 'wrong', 'unhappy')),
    reason           TEXT NOT NULL DEFAULT '',
    candidate_id     BIGINT,
    dialog_last_at   TIMESTAMPTZ,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_bsqc_owner_day ON bot_sales_qc_findings (owner_id, created_at);
CREATE INDEX IF NOT EXISTS idx_bsqc_dialog ON bot_sales_qc_findings (dialog_id, dialog_last_at);

-- Когда Контролёр последний раз разбирал диалоги владельца: раз в сутки.
CREATE TABLE IF NOT EXISTS bot_sales_qc_runs (
    owner_id  BIGINT PRIMARY KEY,
    ran_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

ALTER TABLE bot_sales_kb_candidates
    DROP CONSTRAINT IF EXISTS bot_sales_kb_candidates_source_check;
ALTER TABLE bot_sales_kb_candidates
    ADD CONSTRAINT bot_sales_kb_candidates_source_check
    CHECK (source IN ('staff', 'gap', 'import', 'quality'));

-- Заказ подтверждён, а «В пути» никто не нажал: напоминание людям один раз.
ALTER TABLE bot_sales_orders ADD COLUMN IF NOT EXISTS stuck_reminded_at TIMESTAMPTZ;
