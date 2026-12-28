"""Изобретение №25 «Передача смены за 30 секунд».

Обещания теряются на стыке смен: уходящий помнит, что обещал перезвонить и
уточнить срок, а приходящий об этом не знает — и клиент ждёт до завтра.

Здесь смена передаётся сама, без планёрки:

* уходящий получает список того, что осталось за ним: диалоги, где клиент
  ждёт ответа, и подтверждённые заказы без отправки;
* приходящий получает тот же список как «что за мной» — по своим диалогам.

Что здесь честно:

* список строится **из данных, а не из слов**: ждёт ли клиент, видно по
  истории диалога (последним говорил он), а заказ — по его статусу. Никаких
  «обещаний», которых никто не записывал;
* **ничего не переназначается**: передача показывает, а решает человек;
* пустой список так и называется — пустым. Это тоже ответ: за смену ничего
  не повисло.
"""
from __future__ import annotations

import logging
from html import escape
from typing import Optional

log = logging.getLogger(__name__)

WINDOW_DAYS = 14        # глубже в прошлое смену не передают
LIMIT = 20
QUOTE_MAX = 90


async def waiting_dialogs(pool, owner_id: int, user_id: int) -> list[dict]:
    """Диалоги человека, где последним говорил клиент."""
    from services import money_queue
    rows = await pool.fetch(
        "SELECT id, bot_id, customer_chat_id, history, last_at, summary"
        "  FROM bot_sales_dialogs"
        " WHERE owner_id=$1 AND assigned_user_id=$2 AND handed_off"
        "   AND stage <> 'closed'"
        f"   AND last_at > now() - INTERVAL '{WINDOW_DAYS} days'"
        " ORDER BY last_at LIMIT $3", int(owner_id), int(user_id), LIMIT)
    out = []
    for r in rows:
        row = dict(r)
        if money_queue.client_spoke_last(row.get("history")):
            out.append({"chat_id": int(row["customer_chat_id"]),
                        "last_at": row.get("last_at"),
                        "said": _last_words(row.get("history"))})
    return out


def _last_words(history) -> str:
    from services import second_touch
    return second_touch.client_question(history)[:QUOTE_MAX]


async def open_orders(pool, owner_id: int, user_id: int) -> list[dict]:
    """Подтверждённые заказы по диалогам человека, которые ещё не отправлены."""
    rows = await pool.fetch(
        "SELECT o.id, o.customer_chat_id, o.total_cents, o.currency, o.status"
        "  FROM bot_sales_orders o"
        "  JOIN bot_sales_dialogs d ON d.bot_id = o.bot_id"
        "   AND d.customer_chat_id = o.customer_chat_id"
        " WHERE o.owner_id=$1 AND d.assigned_user_id=$2"
        "   AND o.status = 'confirmed'"
        f"   AND o.updated_at > now() - INTERVAL '{WINDOW_DAYS} days'"
        " ORDER BY o.updated_at LIMIT $3", int(owner_id), int(user_id), LIMIT)
    return [dict(r) for r in rows]


def _money(cents: int, currency: str) -> str:
    cents = max(0, int(cents or 0))
    return f"{cents // 100}.{cents % 100:02d} {currency or ''}".strip()


def _lines(dialogs: list[dict], orders: list[dict]) -> list[str]:
    out: list[str] = []
    for d in dialogs:
        line = f"• <code>{int(d['chat_id'])}</code> ждёт ответа"
        said = (d.get("said") or "").strip()
        if said:
            line += f": <i>{escape(said)}</i>"
        out.append(line)
    # Суммы заказов — по валютам: складывать разные валюты нельзя.
    for o in orders:
        out.append(f"• заказ №{int(o['id'])} подтверждён, не отправлен — "
                   f"{escape(_money(o.get('total_cents'), o.get('currency')))}")
    return out


def leaving_text(dialogs: list[dict], orders: list[dict]) -> str:
    """Уходящему: что осталось за ним."""
    if not dialogs and not orders:
        return ("✅ <b>Смена сдана</b>\n\nЗа вами ничего не повисло: никто не ждёт "
                "ответа, подтверждённых неотправленных заказов нет.")
    head = (f"🔁 <b>Смена сдана, но за вами осталось: {len(dialogs) + len(orders)}</b>\n\n"
            + "\n".join(_lines(dialogs, orders)))
    return head + ("\n\nПередайте это тому, кто заступает, или закройте сами. "
                   "Сам я ничего не переназначаю.")


def arriving_text(dialogs: list[dict], orders: list[dict]) -> str:
    """Приходящему: что за ним прямо сейчас."""
    if not dialogs and not orders:
        return ("👋 <b>Вы на смене</b>\n\nЗа вами пока ничего не числится: "
                "новые заявки будут приходить сюда.")
    return (f"👋 <b>Вы на смене. За вами: {len(dialogs) + len(orders)}</b>\n\n"
            + "\n".join(_lines(dialogs, orders))
            + "\n\nЭто ваши диалоги и заказы, а не чужие: список собран по тому, "
              "за кем они закреплены.")


async def teams_of(pool, user_id: int) -> list[int]:
    from services import sales_team
    try:
        return [int(t["owner_id"]) for t in await sales_team.teams_of(pool, int(user_id))
                if t.get("owner_id")]
    except Exception:
        log.info("shift_handover: команды человека не прочитаны", exc_info=True)
        return []


async def handover_text(pool, user_id: int, *, leaving: bool) -> str:
    """Сводка по всем командам человека одним сообщением."""
    dialogs: list[dict] = []
    orders: list[dict] = []
    for owner_id in await teams_of(pool, user_id):
        dialogs += await waiting_dialogs(pool, owner_id, user_id)
        orders += await open_orders(pool, owner_id, user_id)
    return (leaving_text(dialogs, orders) if leaving
            else arriving_text(dialogs, orders))


async def notify(pool, bot, user_id: int, *, leaving: bool) -> bool:
    """Отправить сводку человеку. False — не отправилось, смену это не меняет."""
    if bot is None:
        return False
    try:
        text = await handover_text(pool, int(user_id), leaving=leaving)
    except Exception:
        log.warning("shift_handover: сводка для %s не собрана", user_id, exc_info=True)
        return False
    try:
        await bot.send_message(int(user_id), text, parse_mode="HTML")
        return True
    except Exception:
        log.info("shift_handover: сводка человеку %s не доставлена", user_id,
                 exc_info=True)
        return False


async def notify_api(pool, user_id: int, *, leaving: bool) -> Optional[str]:
    """Сводка для мини-аппа: тот же текст, но вернуть, а не отправлять."""
    try:
        return await handover_text(pool, int(user_id), leaving=leaving)
    except Exception:
        log.warning("shift_handover: сводка для %s не собрана", user_id, exc_info=True)
        return None
