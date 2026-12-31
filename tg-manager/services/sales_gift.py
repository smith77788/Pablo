"""Подарок без адреса: покупатель оформляет и оплачивает, адрес указывает получатель.

ЗАЧЕМ. Дарят часто, а адрес, размер и удобное время знает только получатель.
Обычный магазин требует адрес у дарителя — подарок срывается или перестаёт быть
сюрпризом. Здесь, когда в заказе не хватает только адреса, а покупатель пишет
«это подарок», менеджер даёт ссылку для получателя. Получатель открывает бота по
ссылке и сам пишет адрес и время; заказ подтверждается, покупатель и продавец
узнают об этом. Каждый получатель знакомится с магазином — новый покупатель.

Деньги здесь не двигаются: оплата идёт так же, как у обычного заказа этого продавца.
"""
from __future__ import annotations

import json
import logging
import re
import secrets

log = logging.getLogger(__name__)

PREFIX = "gift_"
_GIFT = re.compile(r"подар|в\s+подарок|сюрприз|gift", re.I)
TTL_DAYS = 14


def is_gift(text: str) -> bool:
    """Покупатель говорит, что это подарок. ЧИСТАЯ."""
    return bool(_GIFT.search(text or ""))


def buyer_note(bot_username: str, token: str) -> str:
    """Что сказать дарителю. ЧИСТАЯ."""
    return ("🎁 Отлично, оформим как подарок. Перешлите получателю эту ссылку: "
            f"t.me/{bot_username}?start={PREFIX}{token}\n"
            "Получатель сам укажет адрес и удобное время, а я подтвержу заказ и сообщу вам.")


HINT = ("\n\nЕсли это подарок, напишите «подарок»: адрес и удобное время "
        "укажет сам получатель по ссылке, которую я дам.")

RECIPIENT_HELLO = ("🎁 Вам дарят подарок! Напишите одним сообщением адрес доставки и "
                   "удобное время, и мы всё привезём. Что внутри, не скажем: это сюрприз.")


async def offer(pool, bot_id: int, order_id: int) -> str | None:
    """Создать ссылку получателя для заказа. Текст для дарителя или None."""
    if int(bot_id) <= 0:
        return None          # аккаунт: получатель не может открыть его как бота
    uname = await pool.fetchval("SELECT username FROM managed_bots WHERE bot_id=$1",
                                int(bot_id))
    if not uname:
        return None
    token = await pool.fetchval(
        "SELECT token FROM sales_gift_claims WHERE order_id=$1 AND done_at IS NULL", int(order_id))
    if not token:
        token = secrets.token_urlsafe(9).replace("-", "a").replace("_", "b")
        await pool.execute(
            "INSERT INTO sales_gift_claims(token, order_id, bot_id) VALUES($1,$2,$3)",
            token, int(order_id), int(bot_id))
    return buyer_note(uname, token)


async def claim(pool, bot_id: int, chat_id: int, param: str) -> str | None:
    """Получатель открыл ссылку. Ответ ему или None (ссылка не наша/устарела)."""
    if not param.startswith(PREFIX):
        return None
    token = param[len(PREFIX):]
    row = await pool.fetchrow(
        "SELECT c.token, o.customer_chat_id FROM sales_gift_claims c "
        "JOIN bot_sales_orders o ON o.id=c.order_id "
        "WHERE c.token=$1 AND c.bot_id=$2 AND c.done_at IS NULL "
        "AND c.created_at > now() - make_interval(days => $3)",
        token, int(bot_id), TTL_DAYS)
    if not row:
        return "Эта подарочная ссылка уже использована или устарела."
    if int(row["customer_chat_id"]) == int(chat_id):
        return "Это ссылка для получателя подарка: перешлите её ему."
    await pool.execute("UPDATE sales_gift_claims SET recipient_id=$2, claimed_at=now() "
                       "WHERE token=$1", token, int(chat_id))
    return RECIPIENT_HELLO


async def on_message(pool, http, token: str, bot_id: int, chat_id: int, text: str) -> bool:
    """Ответ получателя с адресом. True — сообщение забрали в подарок."""
    row = await pool.fetchrow(
        "SELECT c.token, c.order_id, o.contact, o.customer_chat_id, o.status, o.owner_id "
        "FROM sales_gift_claims c JOIN bot_sales_orders o ON o.id=c.order_id "
        "WHERE c.bot_id=$1 AND c.recipient_id=$2 AND c.claimed_at IS NOT NULL "
        "AND c.done_at IS NULL ORDER BY c.claimed_at DESC LIMIT 1",
        int(bot_id), int(chat_id))
    if not row:
        return False
    text = (text or "").strip()
    from services import bot_api, sales_contact
    if not sales_contact.plausible_address(text):
        await bot_api.send_message(http, token, int(chat_id),
                                   "Напишите, пожалуйста, полный адрес: город, улица, дом, "
                                   "квартира, и удобное время.")
        return True
    contact = row["contact"] or {}
    if isinstance(contact, str):
        contact = json.loads(contact or "{}")
    contact["address"] = text
    contact["gift_recipient"] = int(chat_id)
    from services.sales_orders import AWAIT_KEY
    contact.pop(AWAIT_KEY, None)
    status = "confirmed" if row["status"] == "new" else row["status"]
    await pool.execute(
        "UPDATE bot_sales_orders SET contact=$2::jsonb, status=$3, updated_at=now() WHERE id=$1",
        int(row["order_id"]), json.dumps(contact), status)
    await pool.execute("UPDATE sales_gift_claims SET done_at=now() WHERE token=$1", row["token"])
    # Заказ подтверждён в обход разговора: склад и кошелёк догоняют статус здесь же.
    from services import sales_cart
    await sales_cart.follow(pool, int(row["order_id"]))
    await bot_api.send_message(http, token, int(chat_id),
                               "Спасибо! Адрес записали, подарок скоро будет у вас 🎁")
    await bot_api.send_message(http, token, int(row["customer_chat_id"]),
                               f"🎁 Получатель указал адрес. Заказ №{row['order_id']} "
                               "подтверждён, сообщим, когда он будет в пути.")
    try:
        import html as _html
        from services import notify_topics
        from services.sales_desk import _main_token
        main = _main_token()
        if main:
            await notify_topics.send_api(
                pool, http, main, int(row["owner_id"]), "leads",
                f"🎁 <b>Подарок: заказ №{row['order_id']} подтверждён</b>\n"
                f"Адрес получателя: {_html.escape(text[:200])}")
    except Exception:
        log.warning("sales_gift: владельцу не сообщили о подарке %s", row["order_id"])
    return True
