-- schema_v446: Куратор знаний бота-продавца.
--
-- Знания продавца (bot_sales_faq) владелец вписывал руками, по одному. Здесь
-- Куратор собирает кандидатов в базу: ответы живых людей после передачи
-- диалога, вопросы, на которые бот не знал ответа, и пары «вопрос клиента →
-- ответ владельца» из выгрузки его собственных переписок. В базу кандидат
-- попадает только решением владельца. Номера телефонов, почты, ники и
-- ссылки вычищаются до записи.
CREATE TABLE IF NOT EXISTS bot_sales_kb_candidates (
    id           BIGSERIAL PRIMARY KEY,
    owner_id     BIGINT NOT NULL,
    persona_id   BIGINT NOT NULL REFERENCES bot_sales_personas(id) ON DELETE CASCADE,
    kind         TEXT NOT NULL CHECK (kind IN ('faq', 'gap')),
    question     TEXT NOT NULL DEFAULT '',
    answer       TEXT NOT NULL DEFAULT '',
    source       TEXT NOT NULL CHECK (source IN ('staff', 'gap', 'import')),
    dedup_key    TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'proposed'
                 CHECK (status IN ('proposed', 'approved', 'rejected')),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    decided_at   TIMESTAMPTZ,
    decided_by   BIGINT,
    UNIQUE (persona_id, dedup_key)
);
CREATE INDEX IF NOT EXISTS idx_bsk_cand_open
    ON bot_sales_kb_candidates (owner_id, created_at) WHERE status = 'proposed';

-- Когда владельцу последний раз писали «Куратор предлагает N знаний»:
-- не чаще раза в 12 часов.
CREATE TABLE IF NOT EXISTS bot_sales_curator_notice (
    owner_id     BIGINT PRIMARY KEY,
    notified_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
