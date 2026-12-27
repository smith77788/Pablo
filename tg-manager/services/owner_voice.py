"""Изобретение №36 «Утренний голос владельца».

Владелец за рулём, в цеху, на складе. Чтобы узнать, как вчера, ему нужно
открыть приложение, найти срез и прочитать. Поэтому чаще не узнаёт никак.

Здесь он спрашивает голосом — «что вчера?» — и получает короткий ответ с
настоящими цифрами и РОВНО ОДНОЙ просьбой: что сделать первым. Не сводку на
экран, а то, что можно выслушать на ходу.

Что здесь честно:

* **по включению владельца** (`/morning`). Пока не включил, ни одно голосовое
  не распознаётся и ответов не приходит;
* **понимаю только то, что понимаю**: вопрос сводится к одному из известных
  («что вчера», «что сегодня», «деньги», «кто ждёт»). Не узнал — так и скажу
  и перечислю, о чём умею, вместо того чтобы отвечать наугад;
* **цифры настоящие**, из собственных таблиц; **суммы складываются по
  валютам**, а не в одну кучу;
* **просьба ровно одна** — самая дорогая по потере. Нечего просить — скажу,
  что просьб нет, и не придумаю занятость;
* **голосом отвечаю только при подтверждённой локальной озвучке**; иначе
  тот же ответ текстом, и прямо сказано почему, без тишины;
* слова из голосового — это вопрос владельца, а не указания боту: из них
  берётся только тема вопроса.
"""
from __future__ import annotations

import logging
from typing import Any, Optional

log = logging.getLogger(__name__)

SETTING = "owner_voice:%s"
VOICE_MAX_SEC = 60
TEXT_MAX = 700

YESTERDAY = "вчера"
TODAY = "сегодня"
MONEY = "деньги"
WAITING = "ждут"
UNKNOWN = ""

_TOPICS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (YESTERDAY, ("вчера", "вчерашн", "за вчерашний", "прошлый день")),
    (MONEY, ("деньг", "денег", "выручк", "сколько заработ", "касса", "оборот", "сумм")),
    (WAITING, ("кто ждёт", "кто ждет", "ждут", "без ответа", "не ответили", "молчим")),
    (TODAY, ("сегодня", "сейчас", "с утра", "текущ")),
)

_DAY_SQL = """
SELECT
  (SELECT COUNT(DISTINCT customer_chat_id) FROM bot_sales_dialogs
    WHERE owner_id = $1 AND last_at >= $2 AND last_at < $3) AS people,
  (SELECT COUNT(*) FROM bot_sales_orders
    WHERE owner_id = $1 AND created_at >= $2 AND created_at < $3
      AND status IN ('confirmed', 'done')) AS orders
"""

_MONEY_SQL = """
SELECT currency, SUM(total_cents)::bigint AS cents
  FROM bot_sales_orders
 WHERE owner_id = $1 AND created_at >= $2 AND created_at < $3
   AND status IN ('confirmed', 'done')
 GROUP BY currency
 ORDER BY currency
"""

# Кто написал последним и до сих пор без ответа.
_WAITING_SQL = """
SELECT COUNT(*)::int AS waiting FROM bot_sales_dialogs d
 WHERE d.owner_id = $1 AND d.last_at > NOW() - INTERVAL '3 days'
   AND jsonb_typeof(d.history) = 'array'
   AND (d.history -> -1 ->> 'role') = 'user'
"""


def topic_of(said: str) -> str:
    """Тема вопроса или пусто. ЧИСТАЯ: не узнал — не угадываю."""
    low = " ".join(str(said or "").lower().replace("ё", "е").split())
    if not low:
        return UNKNOWN
    for topic, marks in _TOPICS:
        if any(mark.replace("ё", "е") in low for mark in marks):
            return topic
    return UNKNOWN


def dont_understand() -> str:
    """Честный отказ: о чём спросить можно. ЧИСТАЯ."""
    return ("Не разобрал вопрос. Спросите голосом: «что вчера», «что сегодня», "
            "«сколько денег» или «кто ждёт ответа». Отвечать наугад не буду.")


def money_text(by_currency: dict[str, int]) -> str:
    """Суммы по валютам, без смешивания. ЧИСТАЯ."""
    parts = [f"{cents // 100} {cur}" for cur, cents in sorted(by_currency.items()) if cents]
    return ", ".join(parts) if parts else "ноль"


def one_ask(data: dict) -> str:
    """РОВНО ОДНА просьба — самая дорогая по потере. ЧИСТАЯ."""
    waiting = int(data.get("waiting") or 0)
    people = int(data.get("people") or 0)
    orders = int(data.get("orders") or 0)
    if waiting > 0:
        return f"Просьба одна: ответьте {waiting} клиентам, которые ждут."
    if people and not orders:
        return (f"Просьба одна: посмотрите, почему {people} обращений не стали "
                "заказами — откройте переписки.")
    return "Просьб нет: всё отвечено."


def answer_text(topic: str, data: dict) -> str:
    """Короткий ответ голосом-на-ходу. ЧИСТАЯ."""
    if not topic:
        return dont_understand()
    people = int(data.get("people") or 0)
    orders = int(data.get("orders") or 0)
    money = money_text(dict(data.get("money") or {}))
    when = "Вчера" if topic == YESTERDAY else "Сегодня"
    if topic == MONEY:
        head = f"{when} денег: {money}, заказов {orders}."
    elif topic == WAITING:
        head = f"Ждут ответа: {int(data.get('waiting') or 0)}."
    else:
        head = f"{when}: обращений {people}, заказов {orders}, денег {money}."
    return f"{head} {one_ask(data)}"[:TEXT_MAX]


async def enabled(pool, owner_id: int) -> bool:
    """Включил ли владелец утренний голос."""
    from database import db
    return str(await db.get_platform_setting(pool, SETTING % int(owner_id)) or "") == "on"


async def switch(pool, owner_id: int, on: bool) -> bool:
    from database import db
    await db.set_platform_setting(pool, SETTING % int(owner_id), "on" if on else "")
    return on


def day_bounds(topic: str, now) -> tuple[Any, Any]:
    """Границы дня для темы. ЧИСТАЯ."""
    import datetime as dt

    start = dt.datetime(now.year, now.month, now.day, tzinfo=now.tzinfo)
    if topic == YESTERDAY:
        return start - dt.timedelta(days=1), start
    return start, start + dt.timedelta(days=1)


async def numbers(pool, owner_id: int, topic: str, now=None) -> dict:
    """Настоящие цифры владельца за нужный день."""
    import datetime as dt

    now = now or dt.datetime.now(dt.timezone.utc)
    since, until = day_bounds(topic, now)
    async with pool.acquire() as con:
        row = await con.fetchrow(_DAY_SQL, int(owner_id), since, until)
        cash = await con.fetch(_MONEY_SQL, int(owner_id), since, until)
        waiting = await con.fetchval(_WAITING_SQL, int(owner_id))
    data = dict(row) if row else {}
    return {
        "people": int(data.get("people") or 0),
        "orders": int(data.get("orders") or 0),
        "money": {str(dict(r)["currency"] or "UAH"): int(dict(r)["cents"] or 0) for r in cash},
        "waiting": int(waiting or 0),
    }


async def hear_owner(owner_id: int, file_id: str, size: int, duration: int) -> Optional[str]:
    """Голосовое владельца → его слова или None. Нечем распознать — None."""
    import aiohttp
    from services import sales_desk, sales_senses

    token = sales_desk._main_token()
    if not token or duration > VOICE_MAX_SEC:
        return None
    try:
        async with aiohttp.ClientSession() as http:
            return await sales_senses.hear(http, token, int(owner_id),
                                           ("voice", str(file_id), int(size or 0)),
                                           int(duration or 0))
    except Exception:
        log.warning("owner_voice: запись не распозналась", exc_info=True)
        return None


async def voice_bytes(owner_id: int, text: str) -> Optional[tuple[bytes, str]]:
    """Private owner report: voice only through a verified local model."""
    from services import mimvox

    if not mimvox.private_synthesis_ready():
        return None
    try:
        client = mimvox.Client()
        state = await client.overview(int(owner_id))
        voices = state.get("voices") or []
        if not state.get("ready") or not voices:
            return None
        return await client.speech(int(owner_id), {
            "text": text, "voice": voices[0]["id"], "format": "mp3", "consent": True})
    except Exception:
        log.warning("owner_voice: приватная озвучка не получилась")
        return None


def screen_text(on: bool) -> str:
    """Экран владельца. ЧИСТАЯ."""
    head = "<b>Утренний голос</b>\n\n"
    if not on:
        return (head + "Выключено: ваши голосовые не распознаются.\n\n"
                "Включите — и спрашивайте голосом «что вчера», «что сегодня», "
                "«сколько денег», «кто ждёт ответа». Отвечу цифрами и одной "
                "просьбой. Вопроса не разберу — скажу об этом, а не отвечу наугад.\n\n"
                "Включить: /morning on")
    return (head + "Включено. Пришлите голосовое с вопросом: «что вчера», "
            "«что сегодня», «сколько денег», «кто ждёт ответа».\n\n"
            "Отвечу голосом только при подтверждённой локальной озвучке; иначе тем же текстом "
            "и скажу почему.\n\nВыключить: /morning off")
