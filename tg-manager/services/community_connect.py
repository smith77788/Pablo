"""Знакомство через связного: один участник сводит двоих.

Отличие от `community_opportunities` (там человек просит знакомства сам):
здесь знакомит третий, и ему это засчитывается во вклад «связного».

  1. Связной отвечает на сообщение первого командой
     `/connect @второй зачем им знать друг друга`.
  2. Оба получают запрос в личные сообщения. Контакты открываются, только если
     согласились ОБА; кто именно отказал, связному не говорим.
  3. Через неделю каждый отдельно отвечает, был ли толк. Только это
     подтверждение даёт связному вес — сам себе он его поставить не может.
"""
from __future__ import annotations

import html
import logging
from typing import Any, Optional

import asyncpg

from services import community_builder as cb

log = logging.getLogger(__name__)

TTL_DAYS = 7
ASK_AFTER_DAYS = 7
BROKER_PER_DAY = 5
REQUESTS_PER_WEEK = 3       # больше стольких запросов в неделю человека не беспокоят
RESULTS = {"deal": "🤝 Есть сделка или проект", "useful": "👍 Было полезно", "none": "Пока ничего"}


def callback(action: str, connect_id: int) -> str:
    return f"cbcn:{action}:{connect_id}"


async def create(pool: asyncpg.Pool, community_id: int, *, broker: int, first: int, second: int,
                 reason: str) -> dict[str, Any]:
    reason = " ".join((reason or "").split())[:400]
    if len(reason) < 10:
        raise ValueError("Напишите, зачем им знать друг друга, хотя бы одно предложение")
    if len({broker, first, second}) != 3:
        raise ValueError("Нужны два других участника: себя знакомят командой /intro")
    a, b = sorted((int(first), int(second)))
    rows = {r["tg_user_id"]: r for r in await pool.fetch(
        "SELECT tg_user_id, open_to_intro FROM cb_members WHERE community_id=$1 AND in_chat AND NOT banned "
        "AND tg_user_id = ANY($2::bigint[])", community_id, [a, b])}
    if len(rows) < 2:
        raise ValueError("Оба должны быть участниками сообщества")
    if not all(r["open_to_intro"] for r in rows.values()):
        raise ValueError("Один из них не открыт к знакомствам. Включить: /me Знакомства: да")
    if int(await pool.fetchval("SELECT COUNT(*) FROM cb_connects WHERE community_id=$1 AND broker_tg=$2 "
                               "AND created_at > now() - interval '1 day'", community_id, broker) or 0) >= BROKER_PER_DAY:
        raise ValueError(f"Не больше {BROKER_PER_DAY} знакомств в сутки")
    for tg in (a, b):
        if int(await pool.fetchval(
                "SELECT COUNT(*) FROM cb_connects WHERE community_id=$1 AND (a_tg=$2 OR b_tg=$2) "
                "AND created_at > now() - interval '7 days'", community_id, tg) or 0) >= REQUESTS_PER_WEEK:
            raise ValueError("Одного из них на этой неделе уже много знакомили. Попробуйте позже")
    r = await pool.fetchrow(
        "INSERT INTO cb_connects(community_id, broker_tg, a_tg, b_tg, reason) VALUES($1,$2,$3,$4,$5) "
        "ON CONFLICT (community_id, a_tg, b_tg) WHERE status IN ('pending','accepted') DO NOTHING RETURNING *",
        community_id, broker, a, b, reason)
    if not r:
        raise ValueError("Их уже знакомили")
    return dict(r)


async def decide(pool: asyncpg.Pool, connect_id: int, tg: int, ok: bool) -> Optional[dict[str, Any]]:
    """Ответ одной стороны. Состоялось — когда согласились обе."""
    r = await pool.fetchrow(
        """UPDATE cb_connects SET
             a_ok=CASE WHEN a_tg=$2 THEN $3 ELSE a_ok END, b_ok=CASE WHEN b_tg=$2 THEN $3 ELSE b_ok END,
             status=CASE WHEN NOT $3 THEN 'declined'
                         WHEN (CASE WHEN a_tg=$2 THEN b_ok ELSE a_ok END) THEN 'accepted' ELSE status END,
             decided_at=CASE WHEN NOT $3 OR (CASE WHEN a_tg=$2 THEN b_ok ELSE a_ok END) THEN now() END
           WHERE id=$1 AND $2 IN (a_tg, b_tg) AND status='pending'
             AND (CASE WHEN a_tg=$2 THEN a_ok ELSE b_ok END) IS NULL
             AND created_at > now() - make_interval(days => $4)
           RETURNING *""", connect_id, tg, ok, TTL_DAYS)
    return dict(r) if r else None


async def set_result(pool: asyncpg.Pool, connect_id: int, tg: int, result: str) -> bool:
    if result not in RESULTS:
        return False
    return bool(await pool.fetchval(
        """UPDATE cb_connects SET a_result=CASE WHEN a_tg=$2 THEN $3 ELSE a_result END,
                                  b_result=CASE WHEN b_tg=$2 THEN $3 ELSE b_result END
           WHERE id=$1 AND $2 IN (a_tg, b_tg) AND status='accepted' AND asked_at IS NOT NULL
             AND (CASE WHEN a_tg=$2 THEN a_result ELSE b_result END)=''
           RETURNING 1""", connect_id, tg, result))


async def member_line(pool: asyncpg.Pool, community_id: int, tg: int, *, contact: bool = False) -> str:
    m = await pool.fetchrow("SELECT full_name, username, specialization FROM cb_members "
                            "WHERE community_id=$1 AND tg_user_id=$2", community_id, tg)
    name = html.escape((m and m["full_name"]) or "участник")
    spec = f", {html.escape(m['specialization'])}" if m and m["specialization"] else ""
    if not contact:
        return name + spec
    link = f"@{html.escape(m['username'])}" if m and m["username"] else f'<a href="tg://user?id={int(tg)}">написать</a>'
    return f"{name}{spec}: {link}"


async def send_requests(pool: asyncpg.Pool, tg_api, com: dict[str, Any], c: dict[str, Any]) -> bool:
    """Запрос обоим. Не дошёл до одного — знакомство снимается целиком."""
    broker = await member_line(pool, com["id"], c["broker_tg"])
    for to, other in ((c["a_tg"], c["b_tg"]), (c["b_tg"], c["a_tg"])):
        try:
            await tg_api.call(
                "sendMessage", chat_id=to, parse_mode="HTML",
                text=f"🔗 {broker} из «{html.escape(com['title'])}» хочет вас познакомить.\n\n"
                     f"С кем: {await member_line(pool, com['id'], other)}\nЗачем: {html.escape(c['reason'])}\n\n"
                     "Контакты откроются, только если согласитесь вы оба.",
                reply_markup={"inline_keyboard": [[{"text": "✅ Познакомиться", "callback_data": callback("ok", c["id"])},
                                                   {"text": "Не сейчас", "callback_data": callback("no", c["id"])}]]})
        except cb.TgError:
            await pool.execute("UPDATE cb_connects SET status='undeliverable', decided_at=now() "
                               "WHERE id=$1 AND status='pending'", c["id"])
            return False
    return True


async def announce(pool: asyncpg.Pool, tg_api, c: dict[str, Any]) -> None:
    """Обе стороны согласились: контакты им, спасибо связному."""
    cid = c["community_id"]
    msgs = [(c["a_tg"], "🔗 Знакомство состоялось.\n" + await member_line(pool, cid, c["b_tg"], contact=True)),
            (c["b_tg"], "🔗 Знакомство состоялось.\n" + await member_line(pool, cid, c["a_tg"], contact=True)),
            (c["broker_tg"], "🔗 Вы познакомили двух участников. Через неделю спрошу их, был ли толк, "
                             "и добавлю это к вашему вкладу.")]
    for to, text in msgs:
        try:
            await tg_api.call("sendMessage", chat_id=to, text=text, parse_mode="HTML")
        except cb.TgError:
            log.info("community_connect %s: сообщение не доставлено", c["id"])


async def tick(pool: asyncpg.Pool, tg_api, com: dict[str, Any]) -> int:
    await pool.execute("UPDATE cb_connects SET status='expired', decided_at=now() WHERE community_id=$1 "
                       "AND status='pending' AND created_at < now() - make_interval(days => $2)", com["id"], TTL_DAYS)
    # Отметка до отправки: обрыв не задаст вопрос второй раз.
    rows = await pool.fetch(
        """UPDATE cb_connects SET asked_at=now() WHERE id IN (
             SELECT id FROM cb_connects WHERE community_id=$1 AND status='accepted' AND asked_at IS NULL
               AND decided_at < now() - make_interval(days => $2) ORDER BY id LIMIT 20)
             AND asked_at IS NULL RETURNING *""", com["id"], ASK_AFTER_DAYS)
    for c in rows:
        for to, other in ((c["a_tg"], c["b_tg"]), (c["b_tg"], c["a_tg"])):
            try:
                await tg_api.call(
                    "sendMessage", chat_id=to, parse_mode="HTML",
                    text=f"Неделю назад вас познакомили: {await member_line(pool, com['id'], other)}. Был толк?\n"
                         "Ответ засчитается тому, кто вас свёл.",
                    reply_markup={"inline_keyboard": [[{"text": label, "callback_data": callback(k, c["id"])}]
                                                      for k, label in RESULTS.items()]})
            except cb.TgError:
                log.info("community_connect %s: вопрос об итоге не доставлен", c["id"])
    return len(rows)
