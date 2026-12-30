"""Изобретение №26 «Ответ, который учится у лучшего оператора».

Лучший оператор уходит — и его знание уходит с ним: как он отвечал на «дорого»,
что писал сомневающемуся, какими словами закрывал. Здесь это знание остаётся в
деле: ответы, **после которых клиент купил**, становятся образцами для
менеджера и подсказками для новичков.

Как находится «тот самый ответ». В диалоге, который довёл до подтверждённого
заказа и который вёл человек (бот после передачи молчит), берётся последняя
пара «вопрос клиента → ответ» перед заказом. Это и есть ответ, после которого
человек купил.

Что здесь честно:

* это **корреляция, а не доказательство**: экран так и говорит — «после этого
  ответа клиент купил», а не «этот ответ продал». Выдавать одно за другое
  нельзя;
* в образцы пара попадает **только решением владельца** — тем же правилом, что
  и в кураторе знаний (`services/sales_curator`);
* из текста вычищается всё, что указывает на человека: телефоны, почты, ники,
  ссылки. Образец — это знание о бизнесе, а не данные клиента;
* болтовня («ок», «спасибо») в образцы не идёт;
* один и тот же вопрос — один образец.
"""
from __future__ import annotations

import json
import logging
from html import escape
from typing import Any, Optional

log = logging.getLogger(__name__)

WINDOW_DAYS = 60
LIMIT = 10
CB = "ba:"
QUOTE_MAX = 300


def _history(raw: Any) -> list[dict]:
    hist = raw
    if isinstance(hist, str):
        try:
            hist = json.loads(hist or "[]")
        except ValueError:
            return []
    return [t for t in hist if isinstance(t, dict)] if isinstance(hist, list) else []


def last_pair(history: Any) -> tuple[str, str]:
    """Последняя пара «вопрос клиента → ответ». Пусто — пары нет."""
    hist = _history(history)
    answer = ""
    for turn in reversed(hist):
        role = str(turn.get("role") or "").lower()
        content = str(turn.get("content") or "").strip()
        if not content:
            continue
        if role == "assistant" and not answer:
            answer = content
            continue
        if role == "user" and answer:
            return content, answer
    return "", ""


def worth_it(question: str, answer: str) -> bool:
    from services import sales_curator
    return sales_curator.worth_it(question, answer)


def clean(text: str) -> str:
    from services import sales_curator
    return sales_curator.anonymize(text)


async def winning_pairs(pool, owner_id: int, *, limit: int = LIMIT) -> list[dict]:
    """Пары из диалогов, которые довёл до заказа человек."""
    rows = await pool.fetch(
        "SELECT d.id AS dialog_id, d.persona_id, d.assigned_user_id, d.history,"
        "       o.id AS order_id, o.total_cents, o.currency, o.created_at"
        "  FROM bot_sales_dialogs d"
        "  JOIN bot_sales_orders o ON o.bot_id = d.bot_id"
        "   AND o.customer_chat_id = d.customer_chat_id"
        " WHERE d.owner_id=$1 AND d.handed_off"
        "   AND o.status IN ('confirmed','shipping','done')"
        f"   AND o.created_at > now() - INTERVAL '{WINDOW_DAYS} days'"
        " ORDER BY o.created_at DESC LIMIT $2", int(owner_id), int(limit) * 4)
    seen: set[str] = set()
    out: list[dict] = []
    from services import sales_curator
    for r in rows:
        question, answer = last_pair(dict(r).get("history"))
        if not (question and answer) or not worth_it(question, answer):
            continue
        key = sales_curator.dedup_key("best", question)
        if key in seen:
            continue
        seen.add(key)
        out.append({"dialog_id": int(r["dialog_id"]),
                    "persona_id": r["persona_id"],
                    "user_id": r["assigned_user_id"],
                    "question": clean(question),
                    "answer": clean(answer),
                    "order_id": int(r["order_id"]),
                    "total_cents": int(r["total_cents"] or 0),
                    "currency": str(r["currency"] or "")})
        if len(out) >= int(limit):
            break
    return out


async def already_example(pool, persona_id: Optional[int], question: str) -> bool:
    """Такой вопрос уже лежит в образцах?"""
    if not persona_id:
        return False
    from services import sales_curator
    key = sales_curator.dedup_key("best", question)
    rows = await pool.fetch(
        "SELECT user_msg FROM bot_sales_examples WHERE persona_id=$1", int(persona_id))
    return any(sales_curator.dedup_key("best", str(r["user_msg"] or "")) == key
               for r in rows)


async def refusal(pool, owner_id: int, pair: dict) -> str:
    """Почему пару нельзя записать в образцы. '' — можно.

    Причин отказа четыре, и раньше все четыре возвращались одним `False`:
    экран мог сказать только «не получилось». Владельцу «уже в образцах» и
    «ответ слишком короткий» говорят разное, поэтому причина названа здесь, а
    `promote` ниже проверяет ТО ЖЕ САМОЕ через эту функцию — второго набора
    правил нет.
    """
    persona_id = pair.get("persona_id")
    if not persona_id:
        return "Диалог не привязан к продавцу — записывать образец некуда"
    own = await pool.fetchval(
        "SELECT 1 FROM bot_sales_personas WHERE id=$1 AND owner_id=$2",
        int(persona_id), int(owner_id))
    if not own:
        return "Продавец не найден"
    question, answer = str(pair.get("question") or ""), str(pair.get("answer") or "")
    if not worth_it(question, answer):
        return "Слишком короткая пара: в образец такое не годится"
    if await already_example(pool, persona_id, question):
        return "Такой вопрос уже лежит в образцах"
    return ""


async def promote(pool, owner_id: int, pair: dict) -> bool:
    """Записать пару в образцы менеджера. Решение владельца, не обход."""
    if await refusal(pool, owner_id, pair):
        return False
    persona_id = pair["persona_id"]
    question = str(pair.get("question") or "")
    answer = str(pair.get("answer") or "")
    await pool.execute(
        "INSERT INTO bot_sales_examples(persona_id, owner_id, user_msg, assistant_msg, ord)"
        " VALUES($1,$2,$3,$4, COALESCE((SELECT MAX(ord) + 1 FROM bot_sales_examples"
        "                                WHERE persona_id=$1), 0))",
        int(persona_id), int(owner_id), clean(question), clean(answer))
    return True


def _money(cents: int, currency: str) -> str:
    cents = max(0, int(cents or 0))
    return f"{cents // 100}.{cents % 100:02d} {currency or ''}".strip()


def pair_text(pair: dict, n: int) -> str:
    who = pair.get("user_id")
    head = f"<b>{n}.</b> После этого ответа клиент купил"
    if pair.get("total_cents"):
        head += f" на {escape(_money(pair['total_cents'], pair.get('currency')))}"
    if who:
        head += f" · вёл <code>{int(who)}</code>"
    return (head + ".\n"
            f"<i>Клиент:</i> {escape(str(pair.get('question'))[:QUOTE_MAX])}\n"
            f"<i>Ответ:</i> {escape(str(pair.get('answer'))[:QUOTE_MAX])}")


def screen_text(pairs: list[dict]) -> str:
    """Экран «Лучшие ответы». Прямо говорит, что это корреляция."""
    if not pairs:
        return ("🏅 <b>Лучшие ответы</b>\n\n"
                "Пока нечего показать: нужны диалоги, которые человек довёл до "
                "подтверждённого заказа. Как только такие появятся, лучшие "
                "ответы будут здесь.")
    out = ["🏅 <b>Лучшие ответы</b>\n",
           "Это <b>совпадение, а не доказательство</b>: клиент купил после такого "
           "ответа — значит, его стоит показать новичкам, а не считать формулой.\n"]
    for i, pair in enumerate(pairs, 1):
        out.append(pair_text(pair, i))
    out.append("\nЛюбую пару можно добавить в образцы менеджера — решаете вы.")
    return "\n\n".join(out)


def buttons(pairs: list[dict]) -> list[list[dict]]:
    return [[{"text": f"➕ {i} в образцы",
              "callback_data": f"{CB}add:{int(p['dialog_id'])}"}]
            for i, p in enumerate(pairs, 1)]


def parse_cb(data: str) -> Optional[int]:
    if not str(data or "").startswith(CB + "add:"):
        return None
    try:
        return int(str(data)[len(CB) + 4:])
    except (TypeError, ValueError):
        return None


async def pair_of(pool, owner_id: int, dialog_id: int) -> Optional[dict]:
    """Пара конкретного диалога владельца. Чужой диалог — None."""
    row = await pool.fetchrow(
        "SELECT id, persona_id, assigned_user_id, history FROM bot_sales_dialogs"
        " WHERE id=$1 AND owner_id=$2", int(dialog_id), int(owner_id))
    if not row:
        return None
    question, answer = last_pair(dict(row).get("history"))
    if not (question and answer):
        return None
    return {"dialog_id": int(row["id"]), "persona_id": row["persona_id"],
            "user_id": row["assigned_user_id"],
            "question": clean(question), "answer": clean(answer),
            "total_cents": 0, "currency": ""}
