-- Экзамен «Менеджера Infragram» (services/platform_sales_exam): итог прогона
-- проверочных диалогов. prompt_print — отпечаток промпта и модели: по нему видно,
-- после какой правки менеджер стал отвечать лучше или хуже.
CREATE TABLE IF NOT EXISTS platform_exam_runs (
    id            BIGSERIAL PRIMARY KEY,
    persona_id    BIGINT,
    passed        INT NOT NULL CHECK (passed >= 0),
    total         INT NOT NULL CHECK (total >= 0),
    fails         JSONB NOT NULL DEFAULT '[]'::jsonb,
    model         TEXT NOT NULL DEFAULT '',
    prompt_print  TEXT NOT NULL DEFAULT '',
    reason        TEXT NOT NULL DEFAULT '',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_platform_exam_runs_at ON platform_exam_runs(created_at DESC);
