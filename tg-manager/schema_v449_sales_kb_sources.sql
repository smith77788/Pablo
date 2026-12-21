-- schema_v449: Куратор знаний берёт кандидатов и с сайта или Telegram-канала.
--
-- При запуске точки владелец может дать ссылку на свой успешный ресурс или на
-- ресурс конкурента (services/sales_source.py). Вопросы и ответы оттуда идут
-- к Куратору знаний кандидатами — в базу попадают только решением владельца.
-- Источник различаем, чтобы владелец видел, откуда кандидат: 'site' — свой
-- сайт или канал, 'rival' — ресурс конкурента.
ALTER TABLE bot_sales_kb_candidates
    DROP CONSTRAINT IF EXISTS bot_sales_kb_candidates_source_check;
ALTER TABLE bot_sales_kb_candidates
    ADD CONSTRAINT bot_sales_kb_candidates_source_check
    CHECK (source IN ('staff', 'gap', 'import', 'quality', 'site', 'rival'));
