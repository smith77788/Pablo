"""Комментарии продают: вопрос под постом получает ответ (изобретение №10).

Боль. Под постом канала люди спрашивают «сколько?», «есть M?», «доставка
есть?» — и эти вопросы живут в группе обсуждения, куда владелец заглядывает
раз в день. Часть заказов умирает прямо там: человек спросил, никто не ответил,
человек ушёл. CRM комментарии не видят вовсе.

Что делает. Если бот менеджера продаж состоит в группе обсуждения канала, он
отвечает на покупательский вопрос прямо в ветке комментариев — тем же знанием
о товарах, что и в личке, — и зовёт продолжить в личке, где можно оформить
заказ.

Границы, намеренно узкие — это чужая публичная ветка, а не наш чат:
  * отвечаем ТОЛЬКО на покупательский вопрос: цена, наличие, размер, доставка.
    Болтовню, споры и благодарности не трогаем совсем;
  * одному человеку под одним постом отвечаем ОДИН раз;
  * под одним постом всего не больше PER_POST ответов, даже разным людям;
  * отвечаем ответом на сам комментарий, без упоминаний и без рассылки;
  * нет менеджера продаж у бота — молчим.
"""
from __future__ import annotations

import logging
import re

log = logging.getLogger(__name__)

PER_POST = 5
MAX_TEXT = 600

#: Явное покупательское намерение: этого достаточно, чтобы ответить.
_WANTS = re.compile(
    r"(сколько|цен[аыу]|почём|почем|стоит|стоимость|прайс|"
    r"в\s+наличии|наличие|остал|"
    r"доставк|отправ|самовывоз|как\s+заказать|как\s+купить|купить|заказать|"
    r"где\s+взять|бронь|забронир)", re.I)

#: Слабый признак: «размер», «цвет», «есть ли» — это вопрос к продавцу только
#: когда человек ВПРЯМЬ спрашивает. Без знака вопроса «какой красивый цвет» —
#: это разговор под постом, и лезть в него бот не должен.
_MAYBE = re.compile(r"(размер|цвет|есть\s+ли|подойдёт|подойдет|влезет)", re.I)

#: Явно не вопрос к продавцу: не лезем в обсуждение.
_SKIP = re.compile(r"(спасибо|благодар|красив|супер|класс|огонь|жду|поздрав)", re.I)


def is_comment(msg: dict) -> dict | None:
    """Комментарий под постом канала → {chat_id, post_id, user, text}. ЧИСТАЯ.

    Комментарий — это ответ на копию поста, которую Telegram сам кладёт в группу
    обсуждения (is_automatic_forward). Обычная болтовня в группе под это не
    подходит, и бот в ней не участвует.
    """
    if not isinstance(msg, dict):
        return None
    chat = msg.get("chat") or {}
    if (chat.get("type") or "") not in ("group", "supergroup"):
        return None
    parent = msg.get("reply_to_message") or {}
    if not parent.get("is_automatic_forward"):
        return None
    user = msg.get("from") or {}
    if not user.get("id") or user.get("is_bot"):
        return None
    text = (msg.get("text") or msg.get("caption") or "").strip()
    if not text:
        return None
    return {"chat_id": int(chat["id"]), "post_id": int(parent.get("message_id") or 0),
            "user": user, "text": text[:MAX_TEXT],
            "message_id": int(msg.get("message_id") or 0)}


def wants_answer(text: str) -> bool:
    """Покупательский ли это вопрос. ЧИСТАЯ."""
    t = (text or "").strip()
    if not t or len(t) < 3:
        return False
    if _WANTS.search(t):
        return True
    if _SKIP.search(t):
        return False
    return bool(_MAYBE.search(t) and "?" in t)


def invite_markup(bot_username: str) -> dict | None:
    """Кнопка «продолжить в личке». ЧИСТАЯ."""
    if not bot_username:
        return None
    return {"inline_keyboard": [[{"text": "💬 Написать в личку",
                                 "url": f"https://t.me/{bot_username}?start=comment"}]]}


async def allowed(pool, bot_id: int, chat_id: int, post_id: int, user_id: int) -> bool:
    """Можно ли ответить: один ответ человеку на пост и предел на пост."""
    seen = await pool.fetchval(
        """SELECT 1 FROM comment_sales_answers
            WHERE bot_id=$1 AND chat_id=$2 AND post_id=$3 AND user_id=$4""",
        int(bot_id), int(chat_id), int(post_id), int(user_id))
    if seen:
        return False
    total = await pool.fetchval(
        """SELECT COUNT(*) FROM comment_sales_answers
            WHERE bot_id=$1 AND chat_id=$2 AND post_id=$3""",
        int(bot_id), int(chat_id), int(post_id))
    return int(total or 0) < PER_POST


async def remember(pool, bot_id: int, chat_id: int, post_id: int, user_id: int) -> None:
    await pool.execute(
        """INSERT INTO comment_sales_answers(bot_id, chat_id, post_id, user_id)
           VALUES($1,$2,$3,$4) ON CONFLICT DO NOTHING""",
        int(bot_id), int(chat_id), int(post_id), int(user_id))


async def handle(pool, http, token: str, bot_id: int, bot_row: dict | None,
                 upd: dict) -> bool:
    """Комментарий под постом → ответ менеджера в ветке. True — обработано."""
    from services import bot_api
    from services import bot_sales_persona as bsp
    c = is_comment(upd.get("message") or {})
    if not c:
        return False
    owner = (bot_row or {}).get("added_by")
    if not owner or not wants_answer(c["text"]):
        # Болтовню под постом бот не комментирует: это чужая ветка.
        return True
    if not await allowed(pool, bot_id, c["chat_id"], c["post_id"], int(c["user"]["id"])):
        return True
    res = await bsp.handle_incoming(pool, bot_id, int(owner), int(c["user"]["id"]),
                                    c["text"],
                                    username=c["user"].get("username") or "",
                                    name=c["user"].get("first_name") or "")
    if res is None:
        return True       # у бота нет менеджера продаж: в комментариях молчим
    reply = (res.get("reply") or "").strip()
    if not reply or res.get("silent"):
        return True
    chunk = bsp.split_reply(reply, max_chunks=1)
    text = bsp.to_telegram_html(chunk[0] if chunk else reply)
    username = str((bot_row or {}).get("username") or "")
    sent = await bot_api._call(
        http, token, "sendMessage", chat_id=c["chat_id"], text=text, parse_mode="HTML",
        reply_parameters={"message_id": c["message_id"], "allow_sending_without_reply": True},
        reply_markup=invite_markup(username))
    if (sent or {}).get("ok"):
        await remember(pool, bot_id, c["chat_id"], c["post_id"], int(c["user"]["id"]))
    else:
        log.warning("comment_sales: ответ в комментариях не ушёл bot=%s", bot_id)
    return True
