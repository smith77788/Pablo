"""Почему сделки проигрываются — спрашиваем при закрытии и складываем в разбор.

ЧТО БЫЛО. Сделку перетаскивали в «Проиграно» одним движением, и на этом всё
кончалось. Доска честно показывала «3 из 10», но почему ушли семеро, не знал
никто. А это самое дорогое знание в продажах: «дорого» лечится рассрочкой,
«выбрали другого» — сравнением, «не сейчас» — возвратом через месяц. Три
разных решения, и без причины не принять ни одного.

КАК ТЕПЕРЬ. При переводе в «Проиграно» экран спрашивает причину: пять готовых
и своя строка. Причина пишется в ту же строку сделки, а разбор складывается по
ОБЕИМ системам — и простым сделкам (`crm_deals`), и карточкам воронки
(`contact_crm`): закрываются они одним действием, и разбор по одной из них
врал бы.

Правила:

* причина не обязательна — отказ отвечать не должен мешать закрыть сделку;
  «не указана» в разборе считается отдельной строкой, а не прячется;
* своя причина режется по длине и хранится как написана: это слова владельца,
  а не ключ справочника; наружу уходит экранированной на стороне экрана;
* разбор считает ЗА ПЕРИОД по `updated_at`: причины позапрошлого года не
  должны спорить с причинами этого квартала.
"""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)

# Пять готовых причин. Шестая — своя строка: списком всего не предусмотреть,
# а заставлять выбирать «другое» без объяснения значит собирать пустоту.
PRESETS: tuple[str, ...] = (
    "Дорого",
    "Выбрали другого",
    "Не сейчас",
    "Перестал отвечать",
    "Не наш клиент",
)
MAX_REASON = 120
NOT_SET = "Причина не указана"

_TABLES = {"d": "crm_deals", "c": "contact_crm"}


def normalize(reason) -> str:
    """Причина к виду, пригодному для хранения. Пустая — пустая строка."""
    text = " ".join(str(reason or "").split())
    return text[:MAX_REASON]


async def save(pool, owner_id: int, kind: str, row_id: int, reason: str) -> bool:
    """Записать причину проигрыша. Только своей строке и только проигранной."""
    table = _TABLES.get(kind)
    text = normalize(reason)
    if not table or not text:
        return False
    got = await pool.fetchval(
        f"UPDATE {table} SET lost_reason = $3 "
        f" WHERE id = $1 AND owner_id = $2 AND stage = 'lost' RETURNING id",
        int(row_id), int(owner_id), text)
    return got is not None


async def save_for_contact(pool, owner_id: int, contact_id: str, reason: str) -> bool:
    """То же для карточки воронки, когда под рукой контакт, а не id строки.

    Экран карточки знает контакт, а не внутренний id `contact_crm`: искать его
    отдельным запросом значило бы два похода в базу ради одной записи.
    """
    text = normalize(reason)
    if not text:
        return False
    got = await pool.fetchval(
        "UPDATE contact_crm SET lost_reason = $3 "
        " WHERE contact_id = $1::uuid AND owner_id = $2 AND stage = 'lost' RETURNING id",
        str(contact_id), int(owner_id), text)
    return got is not None


_BREAKDOWN_SQL = """
WITH closed AS (
    SELECT COALESCE(NULLIF(BTRIM(lost_reason), ''), '') AS reason
      FROM crm_deals
     WHERE owner_id = $1 AND stage = 'lost'
       AND updated_at > NOW() - ($2 || ' days')::interval
    UNION ALL
    SELECT COALESCE(NULLIF(BTRIM(lost_reason), ''), '') AS reason
      FROM contact_crm
     WHERE owner_id = $1 AND stage = 'lost'
       AND updated_at > NOW() - ($2 || ' days')::interval
)
SELECT reason, COUNT(*) AS n FROM closed GROUP BY reason ORDER BY n DESC, reason
"""


# Причины за неделю для сводки: колонка — основной источник, заметка журнала
# («Проиграно: …») — только для строк, у которых колонки ещё нет. Иначе одна и
# та же потеря посчиталась бы дважды, и сводка разошлась бы с доской.
_WEEKLY_SQL = """
WITH closed AS (
    SELECT NULLIF(BTRIM(lost_reason), '') AS reason
      FROM crm_deals
     WHERE owner_id = $1 AND stage = 'lost'
       AND updated_at > NOW() - ($2 || ' days')::interval
    UNION ALL
    SELECT NULLIF(BTRIM(cc.lost_reason), '') AS reason
      FROM contact_crm cc
     WHERE cc.owner_id = $1 AND cc.stage = 'lost'
       AND cc.updated_at > NOW() - ($2 || ' days')::interval
    UNION ALL
    SELECT NULLIF(BTRIM(substr(a.description, 12)), '') AS reason
      FROM contact_crm_activity a
     WHERE a.owner_id = $1 AND a.description LIKE 'Проиграно: %'
       AND a.created_at > NOW() - ($2 || ' days')::interval
       AND NOT EXISTS (
             SELECT 1 FROM contact_crm cc
              WHERE cc.owner_id = a.owner_id AND cc.contact_id = a.contact_id
                AND NULLIF(BTRIM(cc.lost_reason), '') IS NOT NULL)
)
SELECT reason, COUNT(*) AS n FROM closed WHERE reason IS NOT NULL
 GROUP BY reason ORDER BY n DESC, reason LIMIT 5
"""


async def weekly_reasons(pool, owner_id: int, days: int = 7) -> list[tuple[str, int]]:
    """Главные причины за период для недельной сводки: [(причина, сколько)].

    Сводка и доска обязаны отвечать одинаково, поэтому источник один и тот же
    — колонка; старые потери, закрытые до её появления, подбираются из заметок
    журнала и только там, где колонки нет.
    """
    days = max(1, min(int(days or 7), 365))
    rows = await pool.fetch(_WEEKLY_SQL, int(owner_id), str(days))
    return [(str(r["reason"]), int(r["n"])) for r in rows if r["reason"]]


async def breakdown(pool, owner_id: int, days: int = 90) -> dict:
    """Разбор причин за период: список строк и сколько всего проиграно.

    Строка без причины не прячется: «указали 4 из 11» — это само по себе
    ответ владельцу, и подгонять его нечестно.
    """
    days = max(1, min(int(days or 90), 365))
    rows = [dict(r) for r in await pool.fetch(_BREAKDOWN_SQL, int(owner_id), str(days))]
    items, total, named = [], 0, 0
    for r in rows:
        n = int(r["n"] or 0)
        total += n
        label = str(r["reason"] or "")
        if label:
            named += n
            items.append({"reason": label, "count": n})
        else:
            items.append({"reason": "", "label": NOT_SET, "count": n})
    # Безымянная строка — всегда последней: она не причина, а её отсутствие.
    items.sort(key=lambda it: (it["reason"] == "", -it["count"], it["reason"]))
    return {"days": days, "lost_total": total, "named": named, "items": items[:12]}
