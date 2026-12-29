-- schema_v697: дневная сводка по флоту.
--
-- Уведомления по флоту событийные: прокси умер, прогрев встал, аккаунт
-- восстановился или сдался. Для флота в сотни аккаунтов это шум, из которого
-- не складывается ответ на простой вопрос: что со флотом за сутки — сколько
-- работало, сколько простояло и почему. Сводки не было вовсе (BACKLOG, п. 2).
--
-- Таблица та же по смыслу, что crm_weekly_digests: одна сводка в день,
-- sent_day — день, за который она уже ушла (второй процесс не повторит),
-- enabled = FALSE — владелец нажал «Не присылать сводку».
CREATE TABLE IF NOT EXISTS fleet_daily_digests (
    owner_id    BIGINT PRIMARY KEY,
    enabled     BOOLEAN NOT NULL DEFAULT TRUE,
    sent_day    DATE,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
