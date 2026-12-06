-- Метки аккаунтов — ОДИН источник правды: tg_accounts.tags[].
--
-- Их было два, и это молча ломало выбор аккаунтов для операций:
--   * бот (одиночный редактор метк и account_bulk_attrs.add_role/remove_role)
--     писал в массив tg_accounts.tags[];
--   * мини-апп (чипы фильтра, масс-действия add_tag/remove_tag, подсчёт) —
--     в отдельную таблицу account_tags (schema_v314).
--
-- А дверь выбора аккаунтов для КАЖДОЙ операции (services/flood_engine:
-- `a.tags @> $N::text[]`) читает только массив. То есть метка, поставленная в
-- приложении, для операций не существовала: владелец помечал аккаунты
-- «рассылка», просил операцию взять их по метке — и получал пустой набор, а
-- экран при этом честно показывал метку на строке.
--
-- Здесь метки из таблицы доливаются в массив (объединение, без дублей и без
-- потери того, что уже стоит в массиве), после чего таблица удаляется: живой
-- дубль ждёт, пока его снова выберут вместо массива.
UPDATE tg_accounts a
   SET tags = (
        SELECT ARRAY(
            SELECT DISTINCT x FROM unnest(
                COALESCE(a.tags, '{}'::text[])
                || COALESCE((SELECT array_agg(t.tag) FROM account_tags t
                              WHERE t.account_id = a.id), '{}'::text[])
            ) AS x
             WHERE x IS NOT NULL AND x <> ''
             ORDER BY x))
 WHERE EXISTS (SELECT 1 FROM account_tags t WHERE t.account_id = a.id);

DROP TABLE IF EXISTS account_tags;
