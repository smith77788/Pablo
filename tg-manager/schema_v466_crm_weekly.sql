-- schema_v466: «Совет директоров» — недельная сводка CRM владельцу.
--
-- Одна сводка в неделю, в понедельник утром по поясу владельца. sent_week —
-- понедельник недели, за которую сводка уже ушла: второй процесс её не
-- повторит. enabled = FALSE — владелец нажал «Не присылать сводку».
CREATE TABLE IF NOT EXISTS crm_weekly_digests (
    owner_id    BIGINT PRIMARY KEY,
    enabled     BOOLEAN NOT NULL DEFAULT TRUE,
    sent_week   DATE,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
