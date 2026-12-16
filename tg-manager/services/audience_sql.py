"""Подписчики ботов владельца одним проходом — общий кусок SQL для экранов.

ЗАЧЕМ. Экраны «Самопиар», «Цели роста», «Аналитика» и список ботов считали
подписчиков КАЖДОГО бота отдельно — коррелированным подзапросом
`(SELECT COUNT(*) FROM bot_users bu WHERE bu.bot_id = mb.bot_id ...)` или
`LEFT JOIN bot_users ... COUNT(DISTINCT bu.user_id)` с группировкой по всем
колонкам бота. На стенде с 1,5 млн подписчиков у 300 ботов это 1,4–4,7 с на
один запрос: подзапрос по разу на бота ходит в таблицу вразнобой, а
`COUNT(DISTINCT)` сортирует все строки подписчиков владельца.

Здесь — тот же счёт за один проход: строки подписчиков берутся по индексу
`bot_id` через массив ботов владельца и сворачиваются хешем по боту. Замер
на том же стенде: 1,4 с → 0,3 с.

`COUNT(*)` вместо `COUNT(DISTINCT bu.user_id)` — то же самое число: пара
(bot_id, user_id) в bot_users уникальна (`bot_users_bot_id_user_id_key`), то
есть внутри одного бота человек и так встречается один раз.

Параметр `$1` — владелец (`managed_bots.added_by`), как во всех запросах,
куда этот кусок вставляется. Результат: `bot_id`, `subs` (живые подписчики:
активен, не заблокировал, не подозрителен), `active` (активен), `total`
(все строки).
"""
from __future__ import annotations

OWNER_BOT_IDS_SQL = "ARRAY(SELECT bot_id FROM managed_bots WHERE added_by = $1)"

SUBS_BY_BOT_SQL = f"""SELECT bu.bot_id,
       COUNT(*) FILTER (WHERE bu.is_active AND NOT bu.is_blocked AND NOT bu.suspect) AS subs,
       COUNT(*) FILTER (WHERE bu.is_active) AS active,
       COUNT(*) AS total
  FROM bot_users bu
 WHERE bu.bot_id = ANY({OWNER_BOT_IDS_SQL})
 GROUP BY bu.bot_id"""

# Только живые подписчики — когда остальные числа не нужны.
REAL_SUBS_BY_BOT_SQL = f"""SELECT bu.bot_id, COUNT(*) AS subs
  FROM bot_users bu
 WHERE bu.bot_id = ANY({OWNER_BOT_IDS_SQL})
   AND bu.is_active AND NOT bu.is_blocked AND NOT bu.suspect
 GROUP BY bu.bot_id"""
