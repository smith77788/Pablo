-- v410: база согласий на приглашения и рассылки.
--
-- Владелец приносит список людей, которые дали согласие на инвайт/рассылку.
-- Раньше такой список уходил в инвайтер как обычная аудитория, и система не
-- знала, кто из людей согласие давал, где и когда. Теперь каждая строка базы
-- хранит источник согласия (форма, бот, сделка, файл партнёра) и его дату:
-- в кампанию-приглашение попадает только человек с записью здесь, а отказ
-- («Отписаться») по-прежнему живёт в contact_opt_out и побеждает согласие.
--
-- target — та же каноническая строка, что в contact_opt_out/invite_target_log:
-- '@username' (нижний регистр), голый numeric id или '+E164'.
CREATE TABLE IF NOT EXISTS consent_contacts (
    owner_id      BIGINT      NOT NULL,
    target        TEXT        NOT NULL,
    source        TEXT        NOT NULL,
    consented_at  TIMESTAMPTZ,
    batch_id      TEXT        NOT NULL,
    imported_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (owner_id, target)
);
CREATE INDEX IF NOT EXISTS idx_consent_contacts_batch
    ON consent_contacts(owner_id, batch_id);
