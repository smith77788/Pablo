"""Заявка на вступление — это лид.

ЗАЧЕМ. Человек, подавший заявку в канал или группу продавца, уже показал интерес,
но для CRM он безымянный подписчик. Telegram разрешает боту-админу первым
написать тому, кто подал заявку (поле user_chat_id). Если продавец включил это,
бот его менеджера продаж здоровается и спрашивает, что человек ищет; ответ
приходит в обычную личку бота и дальше его ведёт менеджер продаж. Заявку
по-прежнему одобряет владелец или его правила: бот её не трогает.
"""
from __future__ import annotations

import html
import logging

log = logging.getLogger(__name__)


def greeting(chat_title: str, persona: dict) -> str:
    """Первое сообщение человеку, подавшему заявку. ЧИСТАЯ."""
    who = (persona.get("name") or "").strip()
    intro = f"Здравствуйте! Я {html.escape(who)}, " if who else "Здравствуйте! Я "
    where = f"«{html.escape(chat_title)}»" if chat_title else "наш канал"
    return (f"{intro}менеджер {where}. Вижу вашу заявку на вступление. "
            "Подскажите, что вас интересует? Помогу подобрать и отвечу на вопросы.")


async def enabled(pool, owner_id: int) -> bool:
    return bool(await pool.fetchval(
        "SELECT join_lead FROM seller_public WHERE owner_id=$1", int(owner_id)))


async def set_enabled(pool, owner_id: int, on: bool) -> None:
    await pool.execute(
        "INSERT INTO seller_public(owner_id, join_lead, updated_at) VALUES($1,$2,now()) "
        "ON CONFLICT (owner_id) DO UPDATE SET join_lead=$2, updated_at=now()",
        int(owner_id), bool(on))


async def maybe_greet(pool, http, token: str, bot_id: int, owner_id: int, cjr: dict) -> bool:
    """Поздороваться с подавшим заявку. True — написали."""
    user_chat = cjr.get("user_chat_id")
    user = cjr.get("from") or {}
    if not user_chat or user.get("is_bot") or not await enabled(pool, owner_id):
        return False
    from services import bot_api
    from services import bot_sales_persona as bsp
    persona = await bsp.get_persona_for_bot(pool, int(bot_id))
    if not persona or int(persona.get("owner_id") or 0) != int(owner_id):
        return False
    title = ((cjr.get("chat") or {}).get("title") or "").strip()
    ok, _ = await bot_api.send_message(http, token, int(user_chat), greeting(title, persona))
    if not ok:
        log.info("join_lead: человеку не написать bot=%s", bot_id)
    return bool(ok)
