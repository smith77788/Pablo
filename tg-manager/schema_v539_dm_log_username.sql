-- schema_v539: журнал DM-кампании помнит получателя по @username.
--
-- Получатель из своего списка часто задан только @username, без числового id.
-- Журнал хранил его как tg_user_id=0, а уникальный индекс дедупа держал одну
-- строку 'sent' на (кампания, tg_user_id): всех таких получателей журнал
-- сводил в одну строку «Пользователь 0». Отчёт видел 1 доставку при четырёх
-- отправленных, а повторный прогон кампании (после дневного лимита или
-- деплоя) не узнавал уже получивших и писал им второй раз.
--
-- Теперь у строки есть username, и дедуп для получателей без id идёт по нему.
-- Один файл — одна транзакция: старый индекс снимается только вместе с
-- появлением двух новых, окна без дедупа нет.
ALTER TABLE dm_campaign_log ADD COLUMN IF NOT EXISTS username TEXT;

CREATE UNIQUE INDEX IF NOT EXISTS idx_dm_log_dedup_uid
    ON dm_campaign_log(campaign_id, tg_user_id)
    WHERE status = 'sent' AND tg_user_id <> 0;

CREATE UNIQUE INDEX IF NOT EXISTS idx_dm_log_dedup_uname
    ON dm_campaign_log(campaign_id, lower(username))
    WHERE status = 'sent' AND tg_user_id = 0;

DROP INDEX IF EXISTS idx_dm_log_dedup;
