-- Дожим агента Infragram (services/platform_agent.followup_sweep).
-- Строка занимается ДО отправки: (диалог, шаг) — одна попытка, второе
-- сообщение того же шага не уйдёт даже при рестарте. variant — A/B текста,
-- delivered — Telegram принял сообщение. Итог варианта — оплаты из payments.
CREATE TABLE IF NOT EXISTS platform_followups (
    dialog_id         BIGINT NOT NULL REFERENCES bot_sales_dialogs(id) ON DELETE CASCADE,
    step              SMALLINT NOT NULL CHECK (step IN (1, 2)),
    variant           TEXT NOT NULL CHECK (variant IN ('a', 'b')),
    customer_chat_id  BIGINT NOT NULL,
    delivered         BOOLEAN NOT NULL DEFAULT FALSE,
    sent_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (dialog_id, step)
);
CREATE INDEX IF NOT EXISTS idx_platform_followups_sent ON platform_followups(sent_at);
