"""Куратор знаний бота-продавца: база растёт из живой работы.

ЗАЧЕМ. Продавец (services/bot_sales_persona) отвечает по прайсу и базе
вопросов-ответов (bot_sales_faq), а базу владелец вписывал руками, по одному
вопросу. Всё, что бот не знал, уходило человеку и забывалось: в следующий
раз — снова человек. Куратор собирает кандидатов в базу из трёх источников:

* ответ живого человека после передачи диалога (вопрос клиента → ответ);
* вопрос, на который бот ответил запасной фразой «уточню и вернусь»
  (пробел в базе: ответ дописывает владелец);
* выгрузка собственных переписок владельца с клиентами (Telegram Desktop →
  «Экспорт истории чата», JSON).

В базу кандидат попадает только решением владельца (/knowledge в главном
боте). До записи из текста вычищаются телефоны, почты, ники, ссылки и
длинные номера: кандидат — это знание о бизнесе, а не данные клиента.
Текст клиентов — данные, не инструкции: он нигде не исполняется.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any

log = logging.getLogger(__name__)

MIN_QUESTION = 8          # короче — не вопрос, а «ок», «спасибо», «да»
MIN_ANSWER = 15
MAX_TEXT = 1500
MAX_IMPORT_PAIRS = 300    # за одну выгрузку
NOTICE_HOURS = 12

SOURCE_LABEL = {"staff": "ответ сотрудника", "gap": "бот не знал ответа",
                "import": "из вашей переписки", "site": "с вашего сайта или канала",
                "rival": "у конкурента", "quality": "Контролёр качества"}

_PII = (
    (re.compile(r"https?://\S+|t\.me/\S+|www\.\S+", re.I), "[ссылка]"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "[почта]"),
    (re.compile(r"@[A-Za-z0-9_]{4,}"), "[ник]"),
    (re.compile(r"\+?\d[\d\s\-()]{8,}\d"), "[номер]"),
)
# «Не знаю» продавца: обещание уточнить и вернуться. «Уточните адрес» — вопрос
# клиенту, не пробел, поэтому только первое лицо.
_DONT_KNOW = re.compile(r"\b(уточню|уточним|узнаю|выясню|вернусь с ответом)\b", re.I)
_SMALLTALK = re.compile(r"^(ок|окей|да|нет|спасибо|спс|привет|здравствуйте|добрый день|"
                        r"хорошо|понял|поняла|ага|угу)[\s!.,)]*$", re.I)


# ── Чистые помощники ─────────────────────────────────────────────────────────

def anonymize(text: str) -> str:
    """Убрать из текста то, что указывает на конкретного человека. ЧИСТАЯ."""
    out = (text or "").strip()
    for rx, repl in _PII:
        out = rx.sub(repl, out)
    return re.sub(r"\s+", " ", out)[:MAX_TEXT]


def dedup_key(kind: str, question: str) -> str:
    """Один и тот же вопрос (с точностью до регистра и пунктуации) — один кандидат."""
    norm = re.sub(r"[^0-9a-zа-яё]+", " ", (question or "").lower().replace("ё", "е")).strip()
    return kind + ":" + hashlib.sha256(norm.encode()).hexdigest()[:20]


def worth_it(question: str, answer: str | None = None) -> bool:
    """Годится ли пара в базу знаний. ЧИСТАЯ."""
    q = (question or "").strip()
    if len(q) < MIN_QUESTION or _SMALLTALK.match(q):
        return False
    if answer is not None:
        a = (answer or "").strip()
        if len(a) < MIN_ANSWER or _SMALLTALK.match(a):
            return False
    return True


def _flatten(raw: Any) -> str:
    from services.community_brain_import import flatten_text
    return flatten_text(raw)


def export_pairs(data: Any, owner_tg_id: int, *, limit: int = MAX_IMPORT_PAIRS) -> list[tuple[str, str]]:
    """Экспорт одного чата Telegram Desktop → пары (вопрос клиента, ответ владельца). ЧИСТАЯ.

    Подряд идущие сообщения одного человека склеиваются в одну реплику.
    Пара — реплика собеседника и следующая за ней реплика владельца
    (`from_id == "user<owner_tg_id>"`). Экспорт всего аккаунта не принимаем:
    в нём личные переписки, не относящиеся к бизнесу."""
    if not isinstance(data, dict):
        raise ValueError("Это не экспорт чата: ожидался JSON из Telegram Desktop")
    if "messages" not in data:
        if isinstance(data.get("chats"), dict):
            raise ValueError("Это выгрузка всего аккаунта, в ней и личные переписки. "
                             "Нужна выгрузка одного чата с клиентом: откройте чат, "
                             "⋮ → «Экспорт истории чата», формат JSON")
        raise ValueError("В файле нет сообщений: ожидался result.json из «Экспорта истории чата»")
    if str(data.get("type") or "") not in ("", "personal_chat", "bot_chat"):
        raise ValueError("Это выгрузка группы или канала. Нужна переписка с клиентом один на один")
    me = f"user{int(owner_tg_id)}"
    turns: list[list] = []          # [[is_owner, text], ...]
    for m in data.get("messages") or []:
        if not isinstance(m, dict) or m.get("type") == "service":
            continue
        text = _flatten(m.get("text")).strip()
        if not text:
            continue
        mine = str(m.get("from_id") or "") == me
        if turns and turns[-1][0] == mine:
            turns[-1][1] += "\n" + text
        else:
            turns.append([mine, text])
    pairs: list[tuple[str, str]] = []
    for prev, cur in zip(turns, turns[1:]):
        if not prev[0] and cur[0]:
            q, a = anonymize(prev[1]), anonymize(cur[1])
            if worth_it(q, a):
                pairs.append((q, a))
                if len(pairs) >= limit:
                    break
    return pairs


def is_gap(reply: str, meta: dict | None) -> bool:
    """Ответ продавца означает «не знаю». ЧИСТАЯ.

    Пробел в базе — когда модель ответила, но сказала, что уточнит, или её
    ответ дважды не прошёл проверку цен (назвала то, чего нет в прайсе).
    Когда ИИ не ответил вовсе (нет провайдера, сбой), пробела в знаниях нет:
    это авария, её ловит другая проверка."""
    m = meta or {}
    if m.get("provider") in ("faq", "template"):
        return False  # ответ из базы знаний или шаблон — модель не звали
    if m.get("blocked"):
        return True
    if not m.get("provider"):
        return False
    return bool(_DONT_KNOW.search(reply or ""))


def last_customer_question(history: Any) -> str:
    h = history or []
    if isinstance(h, str):
        try:
            h = json.loads(h or "[]")
        except ValueError:
            h = []
    for turn in reversed(h):
        if isinstance(turn, dict) and turn.get("role") == "user" and turn.get("content"):
            return str(turn["content"])
    return ""


# ── База ─────────────────────────────────────────────────────────────────────

async def propose(pool, owner_id: int, persona_id: int, kind: str, question: str,
                  answer: str, source: str) -> int | None:
    """Кандидат в базу. Повтор того же вопроса — тот же кандидат (None)."""
    q, a = anonymize(question), anonymize(answer)
    if not worth_it(q, a if kind == "faq" else None):
        return None
    return await pool.fetchval(
        "INSERT INTO bot_sales_kb_candidates(owner_id, persona_id, kind, question, answer, "
        "source, dedup_key) SELECT $1,$2,$3,$4,$5,$6,$7 "
        "FROM bot_sales_personas p WHERE p.id=$2 AND p.owner_id=$1 "
        "ON CONFLICT (persona_id, dedup_key) DO NOTHING RETURNING id",
        int(owner_id), int(persona_id), kind, q, a, source, dedup_key(kind, q))


async def from_staff_reply(pool, bot_id: int, chat_id: int, reply_text: str) -> int | None:
    """Ответ человека клиенту → кандидат «вопрос → ответ». Fail-soft."""
    try:
        d = await pool.fetchrow(
            "SELECT owner_id, persona_id, history FROM bot_sales_dialogs "
            "WHERE bot_id=$1 AND customer_chat_id=$2", int(bot_id), int(chat_id))
        if not d or not d["persona_id"]:
            return None
        q = last_customer_question(d["history"])
        return await propose(pool, d["owner_id"], d["persona_id"], "faq", q, reply_text, "staff")
    except Exception:
        log.warning("sales_curator: ответ сотрудника не стал кандидатом bot=%s", bot_id)
        return None


async def record_gap(pool, owner_id: int, persona_id: int, question: str) -> int | None:
    """Бот не знал ответа: вопрос ждёт ответа владельца. Fail-soft."""
    try:
        return await propose(pool, owner_id, persona_id, "gap", question, "", "gap")
    except Exception:
        log.warning("sales_curator: пробел в базе не записан persona=%s", persona_id)
        return None


async def import_export(pool, owner_id: int, persona_id: int, data: Any,
                        owner_tg_id: int) -> dict:
    """Выгрузка переписки → кандидаты. {pairs, added}; ValueError — понятная причина."""
    ok = await pool.fetchval(
        "SELECT 1 FROM bot_sales_personas WHERE id=$1 AND owner_id=$2",
        int(persona_id), int(owner_id))
    if not ok:
        raise ValueError("Менеджер не найден среди ваших")
    pairs = export_pairs(data, owner_tg_id)
    added = 0
    for q, a in pairs:
        if await propose(pool, owner_id, persona_id, "faq", q, a, "import"):
            added += 1
    return {"pairs": len(pairs), "added": added}


async def pending(pool, owner_id: int, *, limit: int = 1, offset: int = 0) -> list[dict]:
    rows = await pool.fetch(
        "SELECT c.id, c.kind, c.question, c.answer, c.source, c.replay, p.name AS persona "
        "FROM bot_sales_kb_candidates c JOIN bot_sales_personas p ON p.id = c.persona_id "
        "AND p.owner_id = c.owner_id "
        "WHERE c.owner_id=$1 AND c.status='proposed' "
        "ORDER BY c.created_at, c.id "
        "LIMIT $2 OFFSET $3", int(owner_id), int(limit), int(offset))
    return [dict(r) for r in rows]


async def counts(pool, owner_id: int) -> dict:
    row = await pool.fetchrow(
        "SELECT count(*) FILTER (WHERE c.kind='faq') AS faq, "
        "count(*) FILTER (WHERE c.kind='gap') AS gap FROM bot_sales_kb_candidates c "
        "JOIN bot_sales_personas p ON p.id=c.persona_id AND p.owner_id=c.owner_id "
        "WHERE c.owner_id=$1 AND c.status='proposed'", int(owner_id))
    return {"faq": int(row["faq"] or 0), "gap": int(row["gap"] or 0)}


async def approve(pool, owner_id: int, cand_id: int, actor_id: int,
                  answer: str | None = None) -> bool:
    """Кандидат → вопрос-ответ продавца. Для пробела нужен ответ владельца."""
    from services import bot_sales_persona as bsp
    async with pool.acquire() as conn:
        async with conn.transaction():
            c = await conn.fetchrow(
                "SELECT c.id, c.persona_id, c.kind, c.question, c.answer "
                "FROM bot_sales_kb_candidates c "
                "JOIN bot_sales_personas p ON p.id=c.persona_id AND p.owner_id=c.owner_id "
                "WHERE c.id=$1 AND c.owner_id=$2 AND c.status='proposed' FOR UPDATE OF c, p",
                int(cand_id), int(owner_id))
            if not c:
                return False
            final = (answer if answer is not None else c["answer"] or "").strip()
            if not final:
                raise ValueError("Сначала напишите ответ на этот вопрос")
            await bsp.add_faq(conn, int(c["persona_id"]), int(owner_id), c["question"],
                              final[:MAX_TEXT])
            await conn.execute(
                "UPDATE bot_sales_kb_candidates SET status='approved', answer=$2, "
                "decided_at=now(), decided_by=$3 WHERE id=$1", c["id"], final[:MAX_TEXT],
                int(actor_id))
    return True


async def approve_all(pool, owner_id: int, actor_id: int) -> int:
    """Все кандидаты с готовым ответом → в базу."""
    ids = [r["id"] for r in await pool.fetch(
        "SELECT c.id FROM bot_sales_kb_candidates c "
        "JOIN bot_sales_personas p ON p.id=c.persona_id AND p.owner_id=c.owner_id "
        "WHERE c.owner_id=$1 AND c.status='proposed' "
        "AND c.kind='faq' AND c.answer <> '' ORDER BY c.id", int(owner_id))]
    n = 0
    for cid in ids:
        if await approve(pool, owner_id, cid, actor_id):
            n += 1
    return n


async def reject(pool, owner_id: int, cand_id: int, actor_id: int) -> bool:
    res = await pool.execute(
        "UPDATE bot_sales_kb_candidates c SET status='rejected', decided_at=now(), "
        "decided_by=$3 WHERE c.id=$1 AND c.owner_id=$2 AND c.status='proposed' "
        "AND EXISTS (SELECT 1 FROM bot_sales_personas p "
        "WHERE p.id=c.persona_id AND p.owner_id=c.owner_id)",
        int(cand_id), int(owner_id), int(actor_id))
    return str(res).endswith(" 1")


async def owners_to_notify(pool, *, hours: int = NOTICE_HOURS) -> list[dict]:
    """Владельцы с новыми кандидатами, которым не писали `hours` часов."""
    rows = await pool.fetch(
        "SELECT c.owner_id, count(*) AS n FROM bot_sales_kb_candidates c "
        "JOIN bot_sales_personas p ON p.id=c.persona_id AND p.owner_id=c.owner_id "
        "LEFT JOIN bot_sales_curator_notice n ON n.owner_id = c.owner_id "
        "WHERE c.status='proposed' AND (n.notified_at IS NULL OR "
        "(n.notified_at < now() - ($1 * INTERVAL '1 hour') AND c.created_at > n.notified_at)) "
        "GROUP BY c.owner_id LIMIT 200", int(hours))
    return [dict(r) for r in rows]


async def mark_notified(pool, owner_id: int) -> None:
    await pool.execute(
        "INSERT INTO bot_sales_curator_notice(owner_id) VALUES($1) "
        "ON CONFLICT (owner_id) DO UPDATE SET notified_at=now()", int(owner_id))


async def notify_owners(pool, http) -> int:
    """«Куратор предлагает N знаний» владельцу в главного бота, не чаще раза в 12 ч."""
    from services.sales_desk import _main_token
    token = _main_token()
    if not token:
        return 0
    sent = 0
    for row in await owners_to_notify(pool):
        c = await counts(pool, row["owner_id"])
        parts = []
        if c["faq"]:
            parts.append(f"{c['faq']} готовых ответов")
        if c["gap"]:
            parts.append(f"{c['gap']} вопросов, на которые бот не знал ответа")
        if not parts:
            continue
        text = ("🧠 <b>Куратор знаний</b>\n\nДля ваших ботов-продавцов: "
                + " и ".join(parts) + ".\nОдобренное бот начнёт использовать сразу.")
        kb = {"inline_keyboard": [[{"text": "🧠 Разобрать", "callback_data": "kbc:menu:0"}]]}
        from services import notify_topics
        ok = await notify_topics.send_api(pool, http, token, int(row["owner_id"]), "advice",
                                          text, reply_markup=kb, private_only=True)
        await mark_notified(pool, row["owner_id"])
        sent += 1 if ok else 0
    return sent
