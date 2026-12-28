"""«Появилось»: сообщение тем, кто просил товар и сам попросил сообщить.

ЗАЧЕМ. Реестр желаний (crm_wishes, services/crm_promises) знает, кто просил
«синее платье M», а утренний план — что таких трое. Товар появился — владельцу
остаётся написать им. Здесь — готовое сообщение и одна отправка всем, кто
ждёт этот товар.

ПРАВИЛА.
* Только те, кто сам попросил сообщить (crm_wishes.notify), и только по
  нажатию владельца: «Отправить» в мини-аппе после просмотра текста и числа
  получателей. Сама по себе CRM клиентам не пишет.
* Только через бота владельца, которому клиент уже писал (бот-продавец или
  релей): клиент знает этот бот и может его заглушить. Кому написать нечем,
  тот считается и показывается, но не получает ничего.
* Желание закрывается до отправки (двойное нажатие не шлёт дважды) и
  возвращается открытым, если Telegram сообщение не принял.
* Сообщение ложится в релей: ответ клиента придёт владельцу, как обычно.
* Дроп с очередью (план CRM, Д3): если партия ограничена, владелец пишет,
  сколько штук. Сообщение получают первые по очереди — кто раньше попросил
  сообщить; остальные остаются ждать следующую партию, им ничего не уходит.
"""
from __future__ import annotations

import asyncio
import html
import logging

log = logging.getLogger(__name__)

MAX_RECIPIENTS = 200
_PAUSE_S = 0.05

# Кто ждёт товар и через какого бота владельца ему писать (последний, кому он
# писал сам). Без бота — bot_id NULL: такому клиенту написать нечем.
_RECIPIENTS_SQL = """
SELECT * FROM (
SELECT DISTINCT ON (w.contact_id) w.id AS wish_id, w.contact_id, uc.telegram_user_id,
       uc.first_name, uc.username, via.bot_id
  FROM crm_wishes w
  JOIN unified_contacts uc ON uc.id = w.contact_id AND uc.owner_id = w.owner_id
  LEFT JOIN LATERAL (
        SELECT x.bot_id FROM (
            SELECT d.bot_id, d.last_at AS at FROM bot_sales_dialogs d
              JOIN managed_bots b ON b.bot_id = d.bot_id AND b.added_by = w.owner_id
             WHERE d.customer_chat_id = uc.telegram_user_id
            UNION ALL
            SELECT s.bot_id, s.last_activity AS at FROM relay_sessions s
              JOIN managed_bots b ON b.bot_id = s.bot_id AND b.added_by = w.owner_id
             WHERE s.user_id = uc.telegram_user_id) x
         ORDER BY x.at DESC LIMIT 1) via ON TRUE
 WHERE w.owner_id = $1 AND w.item = $2 AND w.status = 'open' AND w.notify
   AND uc.telegram_user_id IS NOT NULL
 ORDER BY w.contact_id, w.id
) q ORDER BY q.wish_id
 LIMIT 500
"""


def draft(item: str) -> str:
    """Черновик сообщения. ЧИСТАЯ: владелец правит его перед отправкой."""
    return (f"Здравствуйте! Вы спрашивали «{item}» — появилось. "
            "Если ещё актуально, напишите, и я всё подготовлю.")


def split(rows: list[dict], places: int | None = None) -> tuple[list[dict], int]:
    """Кому написать можно (через бота) и сколько — нечем. ЧИСТАЯ.

    rows идут по очереди (кто раньше попросил). places — сколько штук в
    партии: пишем только первым places, остальные ждут."""
    ok = [r for r in rows if r.get("bot_id")]
    cap = MAX_RECIPIENTS if not places or places <= 0 else min(int(places), MAX_RECIPIENTS)
    return ok[:cap], len(rows) - len(ok)


NAMES_SHOWN = 5


def who_is_unreachable(rows: list[dict], limit: int = NAMES_SHOWN) -> str:
    """Имена тех, кому написать нечем, одной строкой. ЧИСТАЯ.

    Число «ещё 3 не писали боту» владельцу не помогает: он не знает, КОГО
    догонять руками из своего Telegram. Имена — помогают.
    """
    out = []
    for r in rows:
        if r.get("bot_id"):
            continue
        name = str(r.get("first_name") or "").strip()
        nick = str(r.get("username") or "").strip().lstrip("@")
        who = name or (f"@{nick}" if nick else "без имени")
        if name and nick:
            who = f"{name} (@{nick})"
        out.append(who)
    shown = out[:max(0, int(limit))]
    tail = len(out) - len(shown)
    return ", ".join(shown) + (f" и ещё {tail}" if tail > 0 else "")


async def preview(pool, owner_id: int, item: str) -> dict:
    rows = [dict(r) for r in await pool.fetch(_RECIPIENTS_SQL, int(owner_id), str(item))]
    ok, no_bot = split(rows)
    return {"item": item, "recipients": len(ok), "unreachable": no_bot,
            "unreachable_who": who_is_unreachable(rows), "draft": draft(item)}


async def send(pool, http, owner_id: int, item: str, text: str, places: int | None = None) -> dict:
    """Отправить сообщение всем, кто ждёт товар. Зовётся только по нажатию владельца."""
    from database import db
    from services import bot_api

    text = (text or "").strip()
    if not text:
        raise ValueError("empty text")
    rows = [dict(r) for r in await pool.fetch(_RECIPIENTS_SQL, int(owner_id), str(item))]
    ok, no_bot = split(rows, places)
    waiting = len([r for r in rows if r.get("bot_id")]) - len(ok)
    # Закрыть до отправки: второе нажатие получит пустой список.
    claimed = {int(r["id"]) for r in await pool.fetch(
        "UPDATE crm_wishes SET status = 'done', updated_at = NOW() "
        "WHERE owner_id = $1 AND id = ANY($2::bigint[]) AND status = 'open' RETURNING id",
        int(owner_id), [int(r["wish_id"]) for r in ok])}
    tokens: dict[int, str | None] = {}
    sent = failed = 0
    body = html.escape(text)
    for r in ok:
        if int(r["wish_id"]) not in claimed:
            continue
        bot_id = int(r["bot_id"])
        if bot_id not in tokens:
            b = await db.get_bot(pool, bot_id, int(owner_id))
            tokens[bot_id] = (b or {}).get("token")
        delivered = False
        if tokens[bot_id]:
            try:
                delivered, _ = await bot_api.send_message(http, tokens[bot_id], int(r["telegram_user_id"]), body)
            except Exception:
                log.warning("crm_wish_notify: не отправлено owner=%s bot=%s", owner_id, bot_id)
        if delivered:
            sent += 1
            try:
                sid = await db.get_or_create_relay_session(
                    pool, bot_id, int(r["telegram_user_id"]), r.get("username"), r.get("first_name"))
                await db.save_relay_message(pool, sid, "out", text)
            except Exception:
                log.warning("crm_wish_notify: релей не записан owner=%s", owner_id)
            await pool.execute("UPDATE crm_wishes SET status = 'done', updated_at = NOW() "
                               "WHERE owner_id = $1 AND item = $2 AND contact_id = $3 "
                               "AND status = 'open' AND notify",
                               int(owner_id), str(item), r["contact_id"])
        else:
            failed += 1
            await pool.execute("UPDATE crm_wishes SET status = 'open', updated_at = NOW() "
                               "WHERE id = $1 AND owner_id = $2", int(r["wish_id"]), int(owner_id))
        await asyncio.sleep(_PAUSE_S)
    log.info("crm_wish_notify: owner=%s отправлено=%s не дошло=%s без бота=%s",
             owner_id, sent, failed, no_bot)
    return {"sent": sent, "failed": failed, "unreachable": no_bot, "waiting": waiting}
