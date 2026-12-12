-- Целостность дел о нарушениях (abuse_reports): канал, ответ API, подтверждение
-- оператора, отпечаток доказательств для дедупа и связь с операцией.
--
-- Статусы (services.report_case) — ЧЕСТНЫЙ жизненный цикл обращения:
--   draft | needs_review | insufficient_evidence | confirmed
--   | submitted | send_failed | no_mailbox | invalid | error | unknown
-- «submitted» = запрос ушёл в Telegram/на почту. Это НЕ решение модерации.
--
-- Только ADD/CREATE, идемпотентно.

ALTER TABLE abuse_reports
    ADD COLUMN IF NOT EXISTS channel TEXT NOT NULL DEFAULT 'email',
    ADD COLUMN IF NOT EXISTS api_status TEXT,
    ADD COLUMN IF NOT EXISTS user_confirmed_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS evidence_fingerprint TEXT,
    ADD COLUMN IF NOT EXISTS op_id BIGINT;

CREATE INDEX IF NOT EXISTS idx_abuse_reports_dup
    ON abuse_reports(owner_id, evidence_fingerprint)
    WHERE evidence_fingerprint IS NOT NULL;
