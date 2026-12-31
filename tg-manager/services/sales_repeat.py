"""Менеджер повторных продаж: «пора повторить заказ?» по шаблону владельца.

ЗАЧЕМ. Клиент, который уже купил, — самый дешёвый следующий заказ, но бот
молчал после «выполнен». Здесь через N дней после выполненного заказа бот
пишет клиенту шаблон, который владелец написал и включил сам.

ГРАНИЦЫ. Выключено по умолчанию. Только клиенты, которые сами писали боту и
заказывали у него. Один раз на заказ и не чаще раза в N дней на человека.
«Стоп» («не пишите», «отпишите») выключает напоминания этому человеку сразу,
и дожим молчащих тоже. Модель не зовётся: текст — шаблон владельца.
"""
from __future__ import annotations

import logging
import re

log = logging.getLogger(__name__)

STOP_HINT = "Чтобы больше не получать напоминаний, напишите «стоп»."
_STOP = re.compile(r"^\s*(стоп|stop|отпи[сш]\w*|не пиши\w*|хватит писать|больше не пишите)\b",
                   re.I)


def is_stop(text: str) -> bool:
    """Клиент просит не писать ему. ЧИСТАЯ."""
    t = (text or "").strip()
    # Короткое сообщение целиком: «Стоп, я передумал про пиццу» — не отписка.
    return len(t) <= 30 and bool(_STOP.match(t))


def render(template: str, name: str = "") -> str:
    """Текст напоминания: шаблон владельца, {имя} — имя клиента. ЧИСТАЯ."""
    t = (template or "").strip()
    t = t.replace("{имя}", (name or "").strip() or "").replace("{name}", (name or "").strip())
    t = re.sub(r"\s+([,!.?])", r"\1", re.sub(r"[ \t]{2,}", " ", t))
    t = re.sub(r",([!.?])", r"\1", t).strip()  # «Здравствуйте, {имя}!» без имени
    return f"{t}\n\n{STOP_HINT}"


async def opt_out(pool, bot_id: int, chat_id: int) -> None:
    await pool.execute(
        "UPDATE bot_sales_dialogs SET reminders_off=TRUE, followup_sent_at=COALESCE("
        "followup_sent_at, now()) WHERE bot_id=$1 AND customer_chat_id=$2",
        int(bot_id), int(chat_id))


async def due(pool, limit: int = 100) -> list[dict]:
    from services import sales_points
    rows = await pool.fetch(
        f"""SELECT o.id, o.bot_id, o.customer_chat_id, o.customer_name,
                  p.repeat_message, p.repeat_after_days, mb.token
             FROM bot_sales_orders o
             JOIN bot_sales_personas p ON p.id = o.persona_id AND p.is_active
             JOIN {sales_points.SQL} mb ON mb.bot_id = o.bot_id AND mb.is_active
             JOIN bot_sales_dialogs d ON d.bot_id = o.bot_id
                                     AND d.customer_chat_id = o.customer_chat_id
            WHERE p.repeat_enabled AND COALESCE(p.repeat_message, '') <> ''
              AND o.status = 'done' AND o.repeat_sent_at IS NULL
              AND NOT d.reminders_off AND NOT d.handed_off
              AND o.updated_at < now() - make_interval(days => GREATEST(p.repeat_after_days, 1))
              AND d.last_at < now() - make_interval(days => GREATEST(p.repeat_after_days, 1))
              AND NOT EXISTS (SELECT 1 FROM bot_sales_orders o2
                               WHERE o2.bot_id = o.bot_id
                                 AND o2.customer_chat_id = o.customer_chat_id
                                 AND (o2.created_at > o.created_at
                                      OR o2.repeat_sent_at > now() - make_interval(
                                           days => GREATEST(p.repeat_after_days, 1))))
            ORDER BY o.updated_at LIMIT $1""", int(limit))
    return [{**dict(r), "token": sales_points.token_of(r["bot_id"], r["token"])} for r in rows]


async def sweep(pool, http) -> int:
    """Отправить подошедшие напоминания. Помечаем и при неудаче: иначе шум."""
    from services.auto_responder import _deliver_sales_reply
    sent = 0
    for r in await due(pool):
        await pool.execute("UPDATE bot_sales_orders SET repeat_sent_at=now() WHERE id=$1",
                           r["id"])
        try:
            ok = await _deliver_sales_reply(http, r["token"], r["customer_chat_id"],
                                            render(r["repeat_message"], r["customer_name"]))
        except Exception:
            log.warning("sales_repeat: напоминание по заказу %s не ушло", r["id"])
            ok = False
        sent += 1 if ok else 0
    return sent
