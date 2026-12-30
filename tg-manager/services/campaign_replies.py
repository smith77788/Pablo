"""Отвечают ли на рассылку: честный процент ответов по кампании.

ЧТО БЫЛО. Отчёт кампании знал только судьбу ОТПРАВКИ: дошло, не дошло, кто
заблокировал. Ответил ли хоть кто-нибудь — не знал никто, хотя ради ответов
рассылку и запускают. BACKLOG (пункт 3) назвал это блокером A/B-вариантов:
выбирать победителя не по чему.

КАК ТЕПЕРЬ. Ответ — это входящее сообщение от того же человека тому же
аккаунту флота ПОСЛЕ нашей отправки, в окне WINDOW_DAYS. Такие входящие уже
копит инбокс (``inbox_messages``), отдельной записи заводить не нужно.

ЧЕСТНОСТЬ. Инбокс собирается не со всех аккаунтов: у аккаунта без единого
входящего мы не знаем, ответили ему или нет, и считать такую отправку
«без ответа» значит соврать в нашу же пользу. Поэтому отправки делятся на
измеримые и неизвестные, процент считается ТОЛЬКО от измеримых, а при малом
числе измеримых (MIN_FOR_SHARE) процента нет вовсе: 1 ответ из 3 — это не
33%, это ничего.
"""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)

WINDOW_DAYS = 14
MIN_FOR_SHARE = 20

_SQL = f"""
WITH s AS (
    SELECT l.account_id, l.tg_user_id, l.sent_at, l.variant
      FROM dm_campaign_log l
      JOIN dm_campaigns c ON c.id = l.campaign_id AND c.owner_id = $1
     WHERE l.campaign_id = $2 AND l.status = 'sent'
), cov AS (
    SELECT DISTINCT account_id FROM inbox_messages WHERE owner_id = $1
)
SELECT COUNT(*) AS sent,
       COUNT(*) FILTER (
           WHERE s.account_id NOT IN (SELECT account_id FROM cov)
       ) AS unknown,
       COUNT(*) FILTER (
           WHERE EXISTS (
               SELECT 1 FROM inbox_messages m
                WHERE m.owner_id = $1
                  AND m.account_id = s.account_id
                  AND m.peer_user_id = s.tg_user_id
                  AND m.msg_date > s.sent_at
                  AND m.msg_date < s.sent_at + INTERVAL '{WINDOW_DAYS} days'
           )
       ) AS replied
  FROM s
"""


_BY_VARIANT_SQL = _SQL.replace(
    "SELECT COUNT(*) AS sent,",
    "SELECT COALESCE(s.variant, 0) AS variant, COUNT(*) AS sent,",
).replace("  FROM s\n", "  FROM s\n GROUP BY COALESCE(s.variant, 0)\n")


async def by_variant(pool, owner_id: int, campaign_id: int) -> list[dict] | None:
    """То же, но по вариантам текста (services/dm_variants.py). None — сбой."""
    try:
        rows = await pool.fetch(_BY_VARIANT_SQL, int(owner_id), int(campaign_id))
    except Exception:
        log.exception("campaign_replies.by_variant owner=%s campaign=%s",
                      owner_id, campaign_id)
        return None
    out = []
    for r in rows:
        sent, unknown = int(r["sent"]), int(r["unknown"])
        out.append({"variant": int(r["variant"]), "sent": sent, "unknown": unknown,
                    "replied": int(r["replied"]), "measured": max(sent - unknown, 0)})
    return out


LOW_SHARE = 2.0           # «отвечать некому»: ниже этого доля уже не шум
SILENT_DAYS = 30

_SILENT_SQL = f"""
WITH s AS (
    SELECT l.campaign_id, c.name, l.account_id, l.tg_user_id, l.sent_at
      FROM dm_campaign_log l
      JOIN dm_campaigns c ON c.id = l.campaign_id AND c.owner_id = $1
     WHERE l.status = 'sent'
       AND l.sent_at > now() - ($2::int * interval '1 day')
), cov AS (
    SELECT DISTINCT account_id FROM inbox_messages WHERE owner_id = $1
)
SELECT s.campaign_id, s.name,
       COUNT(*) FILTER (
           WHERE s.account_id IN (SELECT account_id FROM cov)
       ) AS measured,
       COUNT(*) FILTER (
           WHERE EXISTS (
               SELECT 1 FROM inbox_messages m
                WHERE m.owner_id = $1
                  AND m.account_id = s.account_id
                  AND m.peer_user_id = s.tg_user_id
                  AND m.msg_date > s.sent_at
                  AND m.msg_date < s.sent_at + INTERVAL '{WINDOW_DAYS} days'
           )
       ) AS replied
  FROM s
 GROUP BY s.campaign_id, s.name
"""


def silent_of(rows, *, low: float = LOW_SHARE) -> list[dict]:
    """Кампании, на которые почти не отвечают: хуже всех — первой.

    Отбор чистый, без базы: кампания попадает сюда, только если измеримых
    отправок хватает на вывод. «Ноль ответов из трёх» — не молчание аудитории,
    а отсутствие данных.
    """
    out = []
    for r in rows or []:
        measured = int(r.get("measured") or 0)
        sh = share(int(r.get("replied") or 0), measured)
        if sh is None or sh > float(low):
            continue
        out.append({"campaign_id": int(r.get("campaign_id") or 0),
                    "name": (r.get("name") or "").strip() or "Без названия",
                    "measured": measured, "replied": int(r.get("replied") or 0),
                    "share": sh})
    out.sort(key=lambda x: (x["share"], -x["measured"]))
    return out


async def silent(pool, owner_id: int, days: int = SILENT_DAYS) -> list[dict]:
    """Молчаливые кампании за период. Сбой запроса — пустой список."""
    try:
        rows = await pool.fetch(_SILENT_SQL, int(owner_id), int(days))
    except Exception:
        log.exception("campaign_replies.silent owner=%s", owner_id)
        return []
    return silent_of([dict(r) for r in rows])


def share(replied: int, measured: int, min_for_share: int = MIN_FOR_SHARE):
    """Процент ответов от измеримых отправок; None — мерить ещё не на чем."""
    if measured < max(1, int(min_for_share)):
        return None
    return round(100.0 * int(replied) / int(measured), 1)


def note(sent: int, replied: int, unknown: int) -> str:
    """Словами: что именно посчитано, а что мы знать не можем."""
    measured = max(int(sent) - int(unknown), 0)
    if not sent:
        return "Отправок ещё не было."
    if not measured:
        return ("Ответы по этой кампании не видны: входящие этих аккаунтов "
                "в Infragram не собираются.")
    out = f"Ответили {int(replied)} из {measured} отправок, по которым ответ виден."
    if share(replied, measured) is None:
        out += " Процент не считаем: слишком мало отправок, чтобы он что-то значил."
    if unknown:
        out += (f" Ещё {int(unknown)}: входящие этих аккаунтов не собираются, "
                "и ответ по ним неизвестен.")
    return out


async def for_campaign(pool, owner_id: int, campaign_id: int) -> dict | None:
    """Сводка по одной кампании. None — посчитать не удалось (сбой запроса).

    Чужая кампания отдаёт нули: owner_id стоит в самом запросе.
    """
    try:
        row = await pool.fetchrow(_SQL, int(owner_id), int(campaign_id))
    except Exception:
        log.exception("campaign_replies owner=%s campaign=%s", owner_id, campaign_id)
        return None
    if row is None:
        return None
    sent, unknown, replied = int(row["sent"]), int(row["unknown"]), int(row["replied"])
    measured = max(sent - unknown, 0)
    return {
        "sent": sent,
        "replied": replied,
        "unknown": unknown,
        "measured": measured,
        "share": share(replied, measured),
        "window_days": WINDOW_DAYS,
        "note": note(sent, replied, unknown),
    }


_MANY_SQL = _SILENT_SQL.replace(
    "AND l.sent_at > now() - ($2::int * interval '1 day')",
    "AND l.campaign_id = ANY($2::bigint[])",
)


async def for_many(pool, owner_id: int, campaign_ids) -> dict[int, dict]:
    """Доля ответов сразу по списку кампаний: {id: {...}}.

    Список кампаний показывал отправлено и не дошло, но не то, ради чего
    рассылку запускают. Отдельный запрос на строку превратил бы список в
    полсотни запросов, поэтому один запрос на всю страницу.
    """
    ids = [int(x) for x in (campaign_ids or [])]
    if not ids:
        return {}
    try:
        rows = await pool.fetch(_MANY_SQL, int(owner_id), ids)
    except Exception:
        log.exception("campaign_replies.for_many owner=%s", owner_id)
        return {}
    out: dict[int, dict] = {}
    for r in rows:
        measured, replied = int(r["measured"] or 0), int(r["replied"] or 0)
        out[int(r["campaign_id"])] = {
            "measured": measured, "replied": replied,
            "share": share(replied, measured),
        }
    return out


# Кто именно ответил. Доля отвечает «сколько», а разговор ведут с людьми:
# из отчёта надо попадать в саму переписку, а не считать проценты (замысел 8).
_WHO_SQL = f"""
SELECT l.tg_user_id, l.variant, l.sent_at, l.username,
       (SELECT min(m.msg_date) FROM inbox_messages m
         WHERE m.owner_id = $1 AND m.account_id = l.account_id
           AND m.peer_user_id = l.tg_user_id
           AND m.msg_date > l.sent_at
           AND m.msg_date < l.sent_at + INTERVAL '{WINDOW_DAYS} days') AS reply_at,
       (SELECT m.peer_name FROM inbox_messages m
         WHERE m.owner_id = $1 AND m.account_id = l.account_id
           AND m.peer_user_id = l.tg_user_id
         ORDER BY m.msg_date DESC LIMIT 1) AS name
  FROM dm_campaign_log l
  JOIN dm_campaigns c ON c.id = l.campaign_id AND c.owner_id = $1
 WHERE l.campaign_id = $2 AND l.status = 'sent'
   AND EXISTS (SELECT 1 FROM inbox_messages m
                WHERE m.owner_id = $1 AND m.account_id = l.account_id
                  AND m.peer_user_id = l.tg_user_id
                  AND m.msg_date > l.sent_at
                  AND m.msg_date < l.sent_at + INTERVAL '{WINDOW_DAYS} days')
 ORDER BY reply_at DESC NULLS LAST, l.id DESC
 LIMIT $3 OFFSET $4
"""


async def who_replied(pool, owner_id: int, campaign_id: int, *,
                      limit: int = 100, offset: int = 0) -> list[dict] | None:
    """Ответившие: кто, когда и на какой вариант. None — сбой запроса."""
    try:
        rows = await pool.fetch(_WHO_SQL, int(owner_id), int(campaign_id),
                                int(limit), int(offset))
    except Exception:
        log.exception("campaign_replies.who_replied owner=%s campaign=%s",
                      owner_id, campaign_id)
        return None
    out = []
    for r in rows:
        out.append({
            "peer_user_id": int(r["tg_user_id"] or 0),
            "name": (r["name"] or "").strip() or None,
            "username": (r["username"] or "").strip() or None,
            "variant": None if r["variant"] is None else int(r["variant"]),
            "sent_at": r["sent_at"].isoformat() if r["sent_at"] else None,
            "reply_at": r["reply_at"].isoformat() if r["reply_at"] else None,
        })
    return out


# ── Отчёт файлом (замысел 7: на каждую операцию — сообщение, CSV, PDF) ───────
CSV_HEADER = ["Получатель", "Ник", "Номер", "Исход", "Причина",
              "Вариант текста", "Отправлено", "Ответил"]

_CSV_SQL = f"""
SELECT l.tg_user_id, l.username, l.status, l.error_msg, l.variant, l.sent_at,
       (SELECT min(m.msg_date) FROM inbox_messages m
         WHERE m.owner_id = $1 AND m.account_id = l.account_id
           AND m.peer_user_id = l.tg_user_id
           AND m.msg_date > l.sent_at
           AND m.msg_date < l.sent_at + INTERVAL '{WINDOW_DAYS} days') AS reply_at,
       EXISTS (SELECT 1 FROM inbox_messages m
                WHERE m.owner_id = $1 AND m.account_id = l.account_id) AS covered,
       (SELECT m.peer_name FROM inbox_messages m
         WHERE m.owner_id = $1 AND m.account_id = l.account_id
           AND m.peer_user_id = l.tg_user_id
         ORDER BY m.msg_date DESC LIMIT 1) AS name
  FROM dm_campaign_log l
  JOIN dm_campaigns c ON c.id = l.campaign_id AND c.owner_id = $1
 WHERE l.campaign_id = $2
 ORDER BY l.sent_at DESC NULLS LAST, l.id DESC
 LIMIT $3
"""

CSV_LIMIT = 50000


def csv_cell_reply(status, covered, reply_at) -> str:
    """Столбец «Ответил»: да, нет или честное «неизвестно».

    Пустая клетка у аккаунта без сбора входящих была бы прочитана как «нет»:
    сказать «неизвестно» словом дешевле, чем потом спорить с таблицей.
    """
    if str(status or "") != "sent":
        return "не отправлено"
    if reply_at:
        return "да"
    if not covered:
        return "неизвестно"
    return "нет"


def csv_rows(rows) -> list[list[str]]:
    from services.dm_variants import label

    out: list[list[str]] = []
    for r in rows or []:
        uid_ = int(r.get("tg_user_id") or 0)
        var = r.get("variant")
        out.append([
            (r.get("name") or "").strip() or "без имени",
            ("@" + str(r["username"]).lstrip("@")) if r.get("username") else "",
            str(uid_) if uid_ else "",
            str(r.get("status") or ""),
            (r.get("error_msg") or "").strip(),
            "" if var is None else label(int(var)),
            r["sent_at"].strftime("%d.%m.%Y %H:%M") if r.get("sent_at") else "",
            csv_cell_reply(r.get("status"), bool(r.get("covered")), r.get("reply_at")),
        ])
    return out


def cap_csv_rows(rows: list[list[str]], cap: int) -> list[list[str]]:
    """Обрезать файл до `cap` строк и сказать об этом в самом файле.

    `rows` берутся с запасом в одну строку: лишняя строка и есть признак, что
    отправок больше. Тогда последней строкой идёт пояснение — владелец, который
    считает по таблице, должен видеть, что в ней не все.
    """
    rows = list(rows or [])
    if len(rows) <= cap:
        return rows
    width = len(CSV_HEADER)
    note = (f"Файл неполный: сохранены {cap} самых новых отправок, "
            "более ранние в него не вошли.")
    return rows[:cap] + [[note] + [""] * (width - 1)]


async def csv_for_campaign(pool, owner_id: int, campaign_id: int,
                           limit: int = CSV_LIMIT) -> list[list[str]] | None:
    """Строки файла по кампании. None — сбой запроса (пустой файл не врём)."""
    try:
        rows = await pool.fetch(_CSV_SQL, int(owner_id), int(campaign_id), int(limit))
    except Exception:
        log.exception("campaign_replies.csv owner=%s campaign=%s", owner_id, campaign_id)
        return None
    return csv_rows([dict(r) for r in rows])
