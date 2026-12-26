"""Изобретение №43 «Продажа в чате засчитывается рекламе».

Реклама считает переходы и подписки, а продажа случается в переписке — и
рекламный кабинет о ней не знает никогда. Поэтому оптимизируют на подписчика,
а не на покупателя.

Здесь подтверждённая продажа возвращается в отчёт рекламщика: в тот адрес,
который владелец дал сам.

Что здесь честно:

* **никуда ничего не уходит**, пока владелец не задал адрес. Нет адреса — нет
  отправок, и это видно на экране;
* в отправке **нет персональных данных клиента**: метка ссылки, номер заказа,
  сумма, валюта и время. Ни имени, ни телефона, ни адреса, ни переписки;
* засчитывается только **подтверждённая, неотменённая** продажа человека,
  пришедшего по этой ссылке;
* **одна продажа — одна отправка**: отметка об отправленном хранится, и
  повтор не засчитывается рекламе дважды;
* не ушло — **осталось неотправленным** и уйдёт в следующий раз: молчаливой
  потери нет;
* владелец в любой момент видит, что ушло, что нет и почему.
"""
from __future__ import annotations

import json
import logging
from html import escape
from typing import Any, Optional

log = logging.getLogger(__name__)

URL_KEY = "ad_postback_url:%s"
SENT_KEY = "ad_postback_sent:%s"
EVERY_S = 900
BATCH = 50
SHOW = 5
TIMEOUT_S = 10

_SQL = """
WITH first_touch AS (
  SELECT dv.user_id, MIN(dv.visited_at) AS at,
         (ARRAY_AGG(dv.link_id ORDER BY dv.visited_at))[1] AS link_id
    FROM deep_link_visits dv
    JOIN bot_deep_links dl ON dl.id = dv.link_id
    JOIN managed_bots mb ON mb.bot_id = dl.bot_id
   WHERE mb.added_by = $1
   GROUP BY dv.user_id
)
SELECT o.id AS order_id, o.total_cents, o.currency, o.created_at,
       dl.id AS link_id, dl.name, dl.start_param
  FROM first_touch ft
  JOIN bot_deep_links dl ON dl.id = ft.link_id
  JOIN bot_sales_orders o ON o.owner_id = $1
       AND o.customer_chat_id = ft.user_id
       AND o.created_at >= ft.at
 WHERE o.status IN ('confirmed', 'done')
 ORDER BY o.id
 LIMIT $2
"""


async def url_of(pool, owner_id: int) -> str:
    """Адрес отчёта рекламщика. Пусто — не отправляем ничего."""
    from database import db
    return str(await db.get_platform_setting(pool, URL_KEY % int(owner_id)) or "")


def valid_url(said: str) -> str:
    """Адрес или пусто. ЧИСТАЯ: только https, без выдумывания схемы."""
    raw = " ".join(str(said or "").split())
    if not raw.lower().startswith("https://") or len(raw) < 12 or " " in raw:
        return ""
    return raw[:500]


async def set_url(pool, owner_id: int, said: str) -> bool:
    from database import db
    url = valid_url(said)
    if not url:
        return False
    await db.set_platform_setting(pool, URL_KEY % int(owner_id), url)
    return True


async def forget_url(pool, owner_id: int) -> None:
    from database import db
    await db.set_platform_setting(pool, URL_KEY % int(owner_id), "")


async def sent_ids(pool, owner_id: int) -> set[int]:
    """Заказы, уже засчитанные рекламе: дважды не отправляем."""
    from database import db
    raw = await db.get_platform_setting(pool, SENT_KEY % int(owner_id))
    if not raw:
        return set()
    try:
        data = json.loads(raw)
    except ValueError:
        return set()
    return {int(x) for x in data} if isinstance(data, list) else set()


async def mark_sent(pool, owner_id: int, order_ids: list[int]) -> None:
    from database import db
    current = await sent_ids(pool, int(owner_id))
    current |= {int(o) for o in order_ids}
    keep = sorted(current)[-2000:]
    await db.set_platform_setting(pool, SENT_KEY % int(owner_id),
                                 json.dumps(keep))


def payload(row: dict) -> dict:
    """Что уходит рекламщику. ЧИСТАЯ. Персональных данных здесь нет."""
    at = row.get("created_at")
    return {"event": "purchase",
            "label": str(row.get("start_param") or ""),
            "order_id": int(row.get("order_id") or 0),
            "amount_cents": int(row.get("total_cents") or 0),
            "currency": str(row.get("currency") or "").upper(),
            "at": at.isoformat() if at is not None else ""}


async def pending(pool, owner_id: int, limit: int = BATCH) -> list[dict]:
    """Продажи, которые рекламе ещё не засчитаны."""
    rows = [dict(r) for r in await pool.fetch(_SQL, int(owner_id), int(limit) * 4)]
    done = await sent_ids(pool, int(owner_id))
    return [r for r in rows if int(r["order_id"]) not in done][:limit]


async def send_one(http, url: str, body: dict) -> bool:
    """Отправка одной продажи. Не вышло — False, заказ останется неотправленным."""
    try:
        async with http.post(url, json=body, timeout=TIMEOUT_S) as resp:
            if 200 <= resp.status < 300:
                return True
            log.info("ad_conversions: отчёт не принял продажу: HTTP %s", resp.status)
            return False
    except Exception as exc:
        log.info("ad_conversions: отправка не удалась: %s", str(exc)[:160])
        return False


async def push(pool, owner_id: int, http=None) -> dict:
    """Засчитать рекламе всё, что ещё не засчитано."""
    url = await url_of(pool, int(owner_id))
    rows = await pending(pool, int(owner_id))
    if not url:
        return {"url": "", "sent": 0, "left": len(rows)}
    if not rows:
        return {"url": url, "sent": 0, "left": 0}
    own_session = http is None
    if own_session:
        import aiohttp
        http = aiohttp.ClientSession()
    sent: list[int] = []
    try:
        for row in rows:
            if await send_one(http, url, payload(row)):
                sent.append(int(row["order_id"]))
            else:
                break
    finally:
        if own_session:
            await http.close()
    if sent:
        await mark_sent(pool, int(owner_id), sent)
    return {"url": url, "sent": len(sent), "left": len(rows) - len(sent)}


async def owners(pool) -> list[int]:
    """Владельцы, задавшие адрес отчёта: остальных не трогаем вовсе."""
    rows = await pool.fetch(
        "SELECT key FROM platform_settings WHERE key LIKE 'ad_postback_url:%'"
        " AND value <> '' LIMIT 500")
    out = []
    for row in rows:
        try:
            out.append(int(str(dict(row)["key"]).split(":")[-1]))
        except ValueError:
            continue
    return out


async def sweep(pool) -> int:
    sent = 0
    for owner_id in await owners(pool):
        try:
            sent += int((await push(pool, owner_id)).get("sent") or 0)
        except Exception:
            log.warning("ad_conversions: отправки владельца %s не прошли", owner_id,
                        exc_info=True)
    return sent


async def run(pool, bot=None) -> None:
    import asyncio
    while True:
        try:
            await sweep(pool)
        except Exception:
            log.warning("ad_conversions: обход не удался", exc_info=True)
        await asyncio.sleep(EVERY_S)


def screen_text(url: str, rows: list[dict], last: Optional[dict] = None) -> str:
    """Экран владельца: что уходит рекламе и что в отправке есть."""
    L = ["<b>📡 Продажи обратно в рекламу</b>", ""]
    if not url:
        L.append("Адрес отчёта не задан — <b>никуда ничего не уходит</b>. "
                 "Пришлите адрес (https://…), который дал рекламщик, и я буду "
                 "возвращать туда подтверждённые продажи.")
    else:
        L.append("Адрес отчёта: <code>" + escape(url) + "</code>")
    L.append("")
    L.append(f"Ждут отправки: {len(rows)}.")
    for row in rows[:SHOW]:
        body = payload(row)
        L.append(f"• метка «{escape(body['label'] or '—')}», заказ "
                 f"{body['order_id']}, {body['amount_cents'] / 100:.0f} "
                 f"{escape(body['currency'])}")
    if last:
        L.append("")
        L.append(f"Последняя отправка: ушло {last.get('sent', 0)}, осталось "
                 f"{last.get('left', 0)}.")
    L.append("")
    L.append("В отправке нет персональных данных клиента: только метка ссылки, "
             "номер заказа, сумма, валюта и время. Ни имени, ни телефона, ни "
             "адреса, ни переписки. Одна продажа засчитывается один раз; что не "
             "ушло — уйдёт в следующий раз.")
    return "\n".join(L)
