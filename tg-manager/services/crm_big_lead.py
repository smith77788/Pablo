"""Крупный клиент с первого сообщения: владельцу — сразу, пока бот отвечает.

ЗАЧЕМ. Бот-продавец одинаково отвечает и тому, кто спрашивает про одну
кружку, и тому, кто пишет «нужно 200 штук для офиса». Крупный заказ решает
живой человек, и лучше в первые минуты. Здесь первое сообщения клиента бота
сверяется с признаками крупного заказа (опт, партия, количество от BIG_QTY,
для компании, безнал, договор), и владелец получает одно сообщение с
кнопкой во «Входящие».

ПРАВИЛА.
* Только первые FIRST_TURNS сообщения клиента и одно сообщение на клиента
  бота (crm_big_leads, отметка до отправки).
* Без ИИ: только слова и числа в сообщении.
* Тихие часы владельца соблюдаются: тогда не будим.
* Бот продолжает отвечать как обычно; клиенту ничего не уходит отсюда.
"""
from __future__ import annotations

import html
import logging
import re
from typing import Optional

log = logging.getLogger(__name__)

PREF = "lead_reminder"
BIG_QTY = 10
FIRST_TURNS = 3
QUOTE_MAX = 200

_WORDS = re.compile(
    r"\bоптом\b|\bопт\b|оптов|\bпарти[яюи]|корпоратив|для (компании|офиса|сотрудников|отдела|"
    r"мероприятия|свадьбы|ресторана|магазина|кафе)|большой заказ|регулярн\w* поставк|"
    r"на постоянной основе|по безналу|безнал|с ндс|\bндс\b|счет на (юр|компани|ооо|ип|фоп)|"
    r"договор поставки|для юрлица")
_QTY = re.compile(r"(\d{2,6})\s*(шт|штук|единиц|комплект|пар\b|кг|упаков|коробок|ящик)")


def signal(text: Optional[str]) -> Optional[str]:
    """Цитата, если сообщение похоже на крупный заказ; иначе None. ЧИСТАЯ."""
    t = " ".join(str(text or "").split())
    low = t.lower().replace("ё", "е")
    big = bool(_WORDS.search(low))
    if not big:
        for m in _QTY.finditer(low):
            if int(m.group(1)) >= BIG_QTY:
                big = True
                break
    if not big:
        return None
    return t if len(t) <= QUOTE_MAX else t[:QUOTE_MAX - 1].rstrip() + "…"


def text_for_owner(name: str, quote: str) -> str:
    """Сообщение владельцу. ЧИСТАЯ."""
    return ("💎 <b>Похоже, крупный клиент</b>\n"
            f"{html.escape(name or 'Клиент')} пишет боту: «{html.escape(quote)}»\n"
            "Бот уже отвечает. Крупный заказ лучше вести лично — подключитесь, пока клиент на связи.")


def _markup():
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
    rows = []
    try:
        from config import MINI_APP_URL
        from bot.handlers.botmother_menu import _valid_mini_app_url
        url = _valid_mini_app_url((MINI_APP_URL or "").split("#")[0])
        if url:
            rows.append([InlineKeyboardButton(text="📥 Открыть входящие",
                                              web_app=WebAppInfo(url=url + "#inbox"))])
    except Exception:
        log.debug("crm_big_lead: кнопка входящих недоступна", exc_info=True)
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


async def notice(pool, owner_id: int, bot_id: int, chat_id: int, name: str, text: str,
                 turn: int) -> bool:
    """Сообщить владельцу о крупном клиенте. True — сообщение поставлено в доставку."""
    if turn >= FIRST_TURNS:
        return False
    quote = signal(text)
    if not quote:
        return False
    from services import notify_outbox, quiet_hours
    claimed = await pool.fetchval(
        "INSERT INTO crm_big_leads (owner_id, bot_id, chat_id, quote) VALUES ($1, $2, $3, $4) "
        "ON CONFLICT DO NOTHING RETURNING 1", int(owner_id), int(bot_id), int(chat_id), quote)
    if not claimed or await quiet_hours.should_hold(pool, int(owner_id), PREF):
        return False
    return bool(await notify_outbox.enqueue(pool, int(owner_id), PREF,
                                            text_for_owner(name, quote), _markup()))
