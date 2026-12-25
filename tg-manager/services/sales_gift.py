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


_ELIGIBLE = (
    " FROM sales_gift_claims c JOIN bot_sales_orders o ON o.id=c.order_id "
    "JOIN managed_bots b ON b.bot_id=o.bot_id AND b.added_by=o.owner_id "
    "WHERE c.bot_id=o.bot_id AND b.is_active "
    "AND c.done_at IS NULL AND c.created_at > now() - make_interval(days => $3) "
    "AND o.status IN ('new','confirmed') AND jsonb_typeof(o.contact)='object' "
    "AND NULLIF(btrim(o.contact->>'address'),'') IS NULL "
)
_UNAVAILABLE = "Эта подарочная ссылка уже использована или устарела."
_STALE_REPLY = ("Не удалось связать сообщение с действующим подарком; адрес не записан. "
                "Если это обычный вопрос, обратитесь к продавцу.")
_UNKNOWN_REPLY = ("Не удалось подтвердить запись адреса. Не отправляйте его повторно "
                  "до проверки заказа продавцом.")


async def claim(pool, bot_id: int, chat_id: int, param: str) -> str | None:
    """A link can be bound once, to its first eligible recipient."""
    if not param.startswith(PREFIX):
        return None
    if int(chat_id) <= 0:
        return _UNAVAILABLE
    token = param[len(PREFIX):]
    async with pool.acquire() as conn, conn.transaction():
        # Lock the bot in a separate statement: the next Read Committed
        # snapshot must be taken AFTER a competing claim has committed.
        if not await conn.fetchval("SELECT bot_id FROM managed_bots WHERE bot_id=$1 FOR UPDATE",
                                   int(bot_id)):
            return _UNAVAILABLE
        row = await conn.fetchrow(
            "SELECT c.recipient_id, c.claimed_at, o.customer_chat_id" + _ELIGIBLE +
            "AND c.token=$1 AND c.bot_id=$2 FOR UPDATE OF c,o",
            token, int(bot_id), TTL_DAYS)
        if not row:
            return _UNAVAILABLE
        if int(row["customer_chat_id"]) == int(chat_id):
            return "Это ссылка для получателя подарка: перешлите её ему."
        if row["recipient_id"] is not None:
            return (RECIPIENT_HELLO if int(row["recipient_id"]) == int(chat_id)
                    and row["claimed_at"] is not None else _UNAVAILABLE)
        result = await conn.execute("UPDATE sales_gift_claims SET recipient_id=$2, claimed_at=now() "
                                    "WHERE token=$1", token, int(chat_id))
        if result != "UPDATE 1":
            raise RuntimeError("gift claim receipt unavailable")
    return RECIPIENT_HELLO


async def on_message(pool, http, token: str, bot_id: int, chat_id: int, text: str) -> bool:
    """Only one current, unambiguous claim may receive a private address."""
    if int(chat_id) <= 0:
        return False
    text = (text or "").strip()
    from services import bot_api, sales_contact
    matched = False
    address_shaped = sales_contact.plausible_address(text)
    try:
        async with pool.acquire() as conn, conn.transaction():
            await conn.fetchval("SELECT bot_id FROM managed_bots WHERE bot_id=$1 FOR UPDATE",
                                int(bot_id))
            rows = await conn.fetch(
                "SELECT c.token, c.order_id, o.contact, o.customer_chat_id, o.status, o.owner_id"
                + _ELIGIBLE +
                "AND c.bot_id=$1 AND c.recipient_id=$2 AND c.claimed_at IS NOT NULL "
                "AND o.customer_chat_id<>$2 ORDER BY c.token LIMIT 2 FOR UPDATE OF c,o",
                int(bot_id), int(chat_id), TTL_DAYS)
            if not rows:
                # Recent bound context may have expired, been revoked, closed
                # or completed in another worker. Do not route a likely private
                # address into an unrelated sales conversation. Ordinary
                # messages and users with no recent claim retain their route.
                recent = address_shaped and await conn.fetchval(
                    "SELECT EXISTS(SELECT 1 FROM sales_gift_claims "
                    "WHERE bot_id=$1 AND recipient_id=$2 AND "
                    "((done_at IS NULL AND claimed_at > now()-interval '24 hours') OR "
                    "(done_at > now()-interval '5 minutes')))",
                    int(bot_id), int(chat_id))
                if not recent:
                    return False
                # The ordinary address heuristic also recognizes many price
                # questions. Be explicit and bound the uncertain context.
                matched = True
                prompt = _STALE_REPLY
            elif len(rows) != 1:
                matched = True
                prompt = "Не удалось однозначно определить подарок. Адрес не записан; обратитесь к продавцу."
            elif not address_shaped:
                matched = True
                prompt = ("Напишите, пожалуйста, полный адрес: город, улица, дом, "
                          "квартира, и удобное время.")
            else:
                matched = True
                prompt = None
                row = rows[0]
                contact = row["contact"] or {}
                if isinstance(contact, str):
                    contact = json.loads(contact or "{}")
                contact["address"] = text
                contact["gift_recipient"] = int(chat_id)
                from services.sales_orders import AWAIT_KEY
                contact.pop(AWAIT_KEY, None)
                status = "confirmed" if row["status"] == "new" else row["status"]
                order_receipt = await conn.execute(
                    "UPDATE bot_sales_orders SET contact=$2::jsonb, status=$3, updated_at=now() WHERE id=$1",
                    int(row["order_id"]), json.dumps(contact), status)
                claim_receipt = await conn.execute(
                    "UPDATE sales_gift_claims SET done_at=now() WHERE token=$1", row["token"])
                if order_receipt != "UPDATE 1" or claim_receipt != "UPDATE 1":
                    raise RuntimeError("gift delivery receipt unavailable")
    except Exception:
        if not matched and not address_shaped:
            raise
        # Do not pass uncertain private delivery text into ordinary sales.
        # A failed/unknown commit is never acknowledged as success or retried.
        log.warning("sales_gift: delivery receipt unavailable")
        try:
            await bot_api.send_message(http, token, int(chat_id), _UNKNOWN_REPLY)
        except Exception:
            log.warning("sales_gift: private refusal unavailable")
        return True
    try:
        if prompt is not None:
            await bot_api.send_message(http, token, int(chat_id), prompt)
            return True
        await bot_api.send_message(http, token, int(chat_id),
                                   "Спасибо! Адрес записали, подарок скоро будет у вас 🎁")
        await bot_api.send_message(http, token, int(row["customer_chat_id"]),
                                   f"🎁 Получатель указал адрес. Заказ №{row['order_id']} "
                                   "подтверждён, сообщим, когда он будет в пути.")
    except Exception:
        # The order is already committed; do not repeat the action or fall
        # through to the ordinary sales/model handling.
        log.warning("sales_gift: receipt notification unavailable")
        return True
    try:
        from services import notify_topics
        from services.sales_desk import _main_token
        main = _main_token()
        if main:
            # Delivery details stay in the owner-scoped order. Even a generic
            # receipt is private; the leads category can route to a group.
            await notify_topics.send_api(
                pool, http, main, int(row["owner_id"]), "leads",
                f"🎁 <b>Подарок: получены данные доставки заказа №{int(row['order_id'])}</b>\n"
                "Подробности — в карточке заказа.", private_only=True)
    except Exception:
        log.warning("sales_gift: владельцу не сообщили о подарке %s", row["order_id"])
    return True
