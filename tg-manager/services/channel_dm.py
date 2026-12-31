"""Менеджер в личке канала: канал продавца продаёт сам.

ЗАЧЕМ. С Bot API 9.2 у канала есть личка: подписчик пишет «сколько стоит?»
прямо каналу, а не ищет контакт продавца. Если бот менеджера продаж — админ
канала с правом на личные сообщения, такие сообщения приходят ему как сообщения
в особом чате лички (chat.is_direct_messages) с темой на каждого человека.
Здесь менеджер отвечает в эту тему тем же путём, что в личке бота: заказ,
передача человеку, пульт продаж. Каждый канал становится магазином.

Куда отвечать, запоминается в channel_dm_routes: ответ человека с пульта
(sales_desk.deliver_staff_text) уходит в ту же тему лички канала, а не в личку
бота, куда клиент мог и не писать.
"""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)


def route_of(msg: dict) -> dict | None:
    """Сообщение из лички канала → {dm_chat_id, topic_id, user}. ЧИСТАЯ."""
    if not isinstance(msg, dict):
        return None
    chat = msg.get("chat") or {}
    topic = msg.get("direct_messages_topic") or {}
    user = msg.get("from") or topic.get("user") or {}
    if not chat.get("is_direct_messages") or not topic.get("topic_id") or not user.get("id"):
        return None
    if user.get("is_bot"):
        return None
    return {"dm_chat_id": int(chat["id"]), "topic_id": int(topic["topic_id"]), "user": user}


async def remember(pool, bot_id: int, customer_id: int, route: dict) -> None:
    await pool.execute(
        "INSERT INTO channel_dm_routes(bot_id, customer_id, dm_chat_id, topic_id) "
        "VALUES($1,$2,$3,$4) ON CONFLICT (bot_id, customer_id) DO UPDATE SET "
        "dm_chat_id=EXCLUDED.dm_chat_id, topic_id=EXCLUDED.topic_id, updated_at=now()",
        int(bot_id), int(customer_id), route["dm_chat_id"], route["topic_id"])


async def route_for(pool, bot_id: int, customer_id: int) -> dict | None:
    row = await pool.fetchrow(
        "SELECT dm_chat_id, topic_id FROM channel_dm_routes WHERE bot_id=$1 AND customer_id=$2",
        int(bot_id), int(customer_id))
    return dict(row) if row else None


async def send(http, token: str, route: dict, text: str, reply_markup=None,
               parse_mode: str | None = None) -> bool:
    from services import bot_api
    kw = {"chat_id": route["dm_chat_id"], "direct_messages_topic_id": route["topic_id"],
          "text": text}
    if reply_markup:
        kw["reply_markup"] = reply_markup
    if parse_mode:
        kw["parse_mode"] = parse_mode
    res = await bot_api._call(http, token, "sendMessage", **kw)
    return bool((res or {}).get("ok"))


async def handle(pool, http, token: str, bot_id: int, bot_row: dict | None, upd: dict) -> bool:
    """Сообщение в личку канала → ответ менеджера в ту же тему. True — обработано."""
    msg = upd.get("message") or {}
    route = route_of(msg)
    if not route:
        return False
    owner = (bot_row or {}).get("added_by")
    text = (msg.get("text") or msg.get("caption") or "").strip()
    if not owner or not text:
        return True
    user = route["user"]
    customer = int(user["id"])
    await remember(pool, bot_id, customer, route)
    from services import bot_sales_persona as bsp
    from services import draft_stream, sales_desk
    # Ответ потоком: «Думаю…» сразу, до модели (services/draft_stream).
    draft_id = None
    try:
        if draft_stream.enabled():
            draft_id = draft_stream.draft_id_for(customer)
            await draft_stream.thinking(http, token, customer, draft_id)
    except Exception:
        log.debug("channel_dm: черновик не показан bot=%s", bot_id, exc_info=True)
        draft_id = None
    res = await bsp.handle_incoming(pool, bot_id, int(owner), customer, text,
                                    username=user.get("username") or "",
                                    name=user.get("first_name") or "")
    if res is None:
        return True       # у бота нет менеджера продаж: в личке канала молчим
    reply = res.get("reply") or ""
    if reply and not res.get("silent"):
        first = True
        for chunk in bsp.split_reply(reply, max_chunks=2):
            if draft_id and first:
                # Первый кусок открывается на глазах, и сразу за ним уходит
                # настоящее сообщение: черновик эфемерен и сам по себе ответом
                # не считается.
                await draft_stream.reveal(http, token, customer, draft_id, chunk)
            first = False
            if not await send(http, token, route, bsp.to_telegram_html(chunk), parse_mode="HTML"):
                log.warning("channel_dm: ответ в личку канала не ушёл bot=%s", bot_id)
                break
    await sales_desk.after_persona_turn(pool, http, res, owner_id=int(owner), bot_id=bot_id,
                                        chat_id=customer, from_user=user, text=text,
                                        bot_row=bot_row)
    return True
