"""«Эстафета вопросов»: чего нет в базе знаний, знает кто-то из участников.

Живой агент (`community_live`) на вопрос без ответа в базе молчал, и вопрос
тонул в ленте. Теперь круг замыкается:

  1. бот находит участников, чья специализация или прежние материалы базы
     подходят к вопросу, и зовёт их одним сообщением;
  2. участники отвечают реплаем, под сообщением бота появляются кнопки
     «Помог ответ: …»;
  3. автор вопроса нажимает кнопку: ответивший получает +1 к репутации, а
     ответ уходит кандидатом в базу знаний, решает куратор (`community_curator`);
  4. следующему с таким же вопросом бот отвечает сам, со ссылкой на источник.

Вопрос-приглашение (`ai_settings.relay_share`). Когда в чате никто не знает,
вопрос пересылают знакомому специалисту: по ссылке он видит вопрос в личке с
ботом, вступает и отвечает. Решённым вопросом тоже можно поделиться. Повод
вступить здесь конкретный, поэтому чат растёт от своих же вопросов. Наружу
видны текст вопроса и принятый ответ, без имён; ссылка — случайный токен.

Кого зовём: только тех, кто сам разрешил знакомства («Знакомства: да» в /me) и
не скрыл профиль, не больше `MAX_CALLED` на вопрос и `EXPERT_DAILY` раз в
сутки на человека. Включает владелец (`ai_settings.live_relay`).

Текст вопросов и ответов — данные участников: модели он здесь не подаётся.
"""
from __future__ import annotations

import html
import json
import secrets
from datetime import datetime
from typing import Any, Optional
from urllib.parse import quote

import asyncpg

RETENTION_DAYS = 30
MAX_CALLED = 2           # участников на один вопрос
EXPERT_DAILY = 3         # раз в сутки можно позвать одного человека
CHAT_DAILY = 10          # сообщений эстафеты на чат в сутки
MAX_ANSWERS = 5          # ответов-кандидатов на вопрос
MIN_ANSWER = 15          # «да», «+1» и смайлы — не ответ
START_PREFIX = "cbq_"
MIN_FIT = 3              # одно совпадение в специализации или в материалах базы

# Слова, которые есть почти в любом вопросе и о компетенции не говорят.
_COMMON = ("можно", "нужно", "лучше", "сделат", "делать", "работа", "подска", "посове", "знает",
           "кто-ни", "нибудь", "скольк", "какой", "какая", "какие", "почему", "зачем", "где", "кто",
           "стоит", "хочу", "есть", "очень", "сейчас", "просто", "ребят", "привет", "помоги")


def topic_words(text: str) -> set[str]:
    from services.community_brain import stems
    return {w for w in stems(text) if len(w) >= 4 and not w.startswith(_COMMON)}


def _hits(words: set[str], text: str) -> int:
    """Сколько слов вопроса встретилось в тексте, с поправкой на окончания."""
    other = topic_words(text)
    return sum(1 for w in words if any(w.startswith(o) or o.startswith(w) for o in other))


def fit(words: set[str], member: dict[str, Any]) -> int:
    """Насколько участник подходит к вопросу: дело и опыт, а не интересы."""
    return (3 * _hits(words, member.get("specialization") or "")
            + 3 * _hits(words, member.get("kb_topics") or "")
            + 2 * _hits(words, member.get("offers") or "")
            + _hits(words, member.get("about") or ""))


async def find_experts(pool: asyncpg.Pool, community_id: int, question: str, *,
                       asker_tg: int, limit: int = MAX_CALLED) -> list[dict[str, Any]]:
    words = topic_words(question)
    if not words:
        return []
    rows = await pool.fetch(
        """SELECT m.tg_user_id, m.username, m.full_name, m.specialization, m.offers, m.about,
                  m.verified, m.reputation,
                  (SELECT string_agg(a.title || ' ' || array_to_string(a.tags, ' '), ' ')
                     FROM cb_kb_articles a WHERE a.community_id=m.community_id AND a.status='active'
                      AND m.tg_user_id = ANY(a.contributors)) AS kb_topics,
                  (SELECT COUNT(*) FROM cb_open_questions q WHERE q.community_id=m.community_id
                      AND q.created_at > now() - interval '1 day' AND m.tg_user_id = ANY(q.called_tg)) AS called
           FROM cb_members m
           WHERE m.community_id=$1 AND m.tg_user_id<>$2 AND m.in_chat AND NOT m.banned
             AND m.open_to_intro AND m.visibility<>'admins'
           ORDER BY m.reputation DESC, m.id LIMIT 2000""", community_id, asker_tg)
    found = []
    for r in rows:
        m = dict(r)
        m["fit"] = fit(words, m)
        if m["fit"] >= MIN_FIT and int(m["called"] or 0) < EXPERT_DAILY:
            found.append(m)
    found.sort(key=lambda m: (-m["fit"], not m["verified"], int(m["called"] or 0), -int(m["reputation"] or 0)))
    return found[:limit]


async def open_question(pool: asyncpg.Pool, community_id: int, *, question: str, message_id: int,
                        thread_id: Optional[int], asker_tg: int, asker_name: str) -> Optional[dict[str, Any]]:
    """Записать вопрос и подобрать, кого звать. None — вопрос уже записан.

    `experts` пуст и при исчерпанном суточном пределе чата: вопрос остаётся в
    списке владельца, но в чат бот больше не пишет."""
    token = secrets.token_urlsafe(9)
    qid = await pool.fetchval(
        """INSERT INTO cb_open_questions(community_id, tg_thread_id, tg_message_id, asker_tg, asker_name, question,
                                         share_token)
           VALUES($1,$2,$3,$4,$5,$6,$7) ON CONFLICT (community_id, tg_message_id) DO NOTHING RETURNING id""",
        community_id, thread_id, message_id, asker_tg, (asker_name or "")[:120], question.strip()[:1000],
        token)
    if qid is None:
        return None
    today = await pool.fetchval(
        """SELECT COUNT(*) FROM cb_open_questions WHERE community_id=$1 AND bot_message_id IS NOT NULL
             AND created_at > now() - interval '1 day'""", community_id)
    quota = int(today or 0) < CHAT_DAILY
    experts = await find_experts(pool, community_id, question, asker_tg=asker_tg) if quota else []
    return {"id": qid, "experts": experts, "quota": quota, "question": question, "share_token": token}


async def attach_message(pool: asyncpg.Pool, question_id: int, bot_message_id: int, called: list[int]) -> None:
    """Сообщение бота ушло: теперь ответы на него считаются ответами на вопрос."""
    await pool.execute("UPDATE cb_open_questions SET bot_message_id=$2, called_tg=$3::bigint[] WHERE id=$1",
                       question_id, bot_message_id, called)


def call_text(experts: list[dict[str, Any]], *, emoji: bool = True) -> str:
    """Сообщение в чат. Без подходящих участников — приглашение ответить всем."""
    head = "🙋 " if emoji else ""
    tail = "Ответьте реплаем. Автор вопроса отметит, что помогло, и ответ попадёт в базу знаний."
    if not experts:
        return f"{head}В базе знаний ответа пока нет. Кто знает?\n{tail}"
    lines = []
    for m in experts:
        name = html.escape((m.get("full_name") or m.get("username") or "участник")[:60])
        who = f'<a href="tg://user?id={int(m["tg_user_id"])}">{name}</a>'
        spec = html.escape((m.get("specialization") or "")[:80])
        lines.append(f"• {who}" + (f" ({spec})" if spec else ""))
    return f"{head}В базе знаний ответа пока нет, но могут знать:\n" + "\n".join(lines) + f"\n{tail}"


async def note_answer(pool: asyncpg.Pool, community_id: int, *, reply_to: int, message_id: int,
                      author_tg: int, author_name: str, text: str) -> Optional[dict[str, Any]]:
    """Реплай на открытый вопрос (или на сообщение бота о нём) — кандидат в ответ.

    None — это не ответ на вопрос, обработка сообщения идёт обычным путём."""
    text = (text or "").strip()
    if len(text) < MIN_ANSWER:
        return None
    q = await pool.fetchrow(
        """SELECT id, bot_message_id, question, share_token FROM cb_open_questions
           WHERE community_id=$1 AND status='open' AND asker_tg<>$3
             AND (tg_message_id=$2 OR bot_message_id=$2)""", community_id, reply_to, author_tg)
    if not q:
        return None
    await pool.execute(
        """INSERT INTO cb_question_answers(question_id, tg_message_id, author_tg, author_name, text)
           SELECT $1,$2,$3,$4,$5 WHERE (SELECT COUNT(*) FROM cb_question_answers WHERE question_id=$1) < $6
           ON CONFLICT (question_id, tg_message_id) DO NOTHING""",
        q["id"], message_id, author_tg, (author_name or "")[:120], text[:4000], MAX_ANSWERS)
    answers = await pool.fetch(
        "SELECT id, author_name FROM cb_question_answers WHERE question_id=$1 ORDER BY id", q["id"])
    return {**dict(q), "answers": [dict(a) for a in answers]}


def _candidate(q: Any, a: Any, chat_id: int, section_key: str) -> dict[str, Any]:
    from services.community_brain import message_link
    return {"title": q["question"][:200], "body": a["text"], "tags": [], "kind": "qa", "section_key": section_key,
            "sources": [{"message_id": a["tg_message_id"], "thread_id": q["tg_thread_id"],
                         "author": a["author_name"], "author_tg": a["author_tg"],
                         "link": message_link(chat_id, q["tg_thread_id"], a["tg_message_id"]),
                         "quote": a["text"][:200]}],
            "contributors": [int(a["author_tg"])]}


async def accept(pool: asyncpg.Pool, answer_id: int, *, by_tg: int) -> dict[str, Any]:
    """Автор вопроса отметил помогший ответ.

    Закрытие, отметка и кандидат в базу — одной транзакцией; второе нажатие
    вопрос уже не застанет открытым. Права — по id нажавшего."""
    from services import community_agents, community_builder
    from services import community_society as soc
    head = await pool.fetchrow(
        """SELECT q.community_id, q.asker_tg, q.status, c.tg_chat_id FROM cb_question_answers a
           JOIN cb_open_questions q ON q.id=a.question_id JOIN cb_communities c ON c.id=q.community_id
           WHERE a.id=$1""", answer_id)
    if not head:
        raise ValueError("Вопрос уже удалён")
    if int(head["asker_tg"]) != int(by_tg):
        raise ValueError("Отметить ответ может только автор вопроса")
    cid = int(head["community_id"])
    threads = await community_builder.section_threads(pool, cid)
    async with pool.acquire() as conn, conn.transaction():
        q = await conn.fetchrow(
            """UPDATE cb_open_questions SET status='answered', closed_at=now()
               WHERE id=(SELECT question_id FROM cb_question_answers WHERE id=$1) AND status='open'
               RETURNING *""", answer_id)
        if not q:
            raise ValueError("Вопрос уже закрыт")
        a = await conn.fetchrow("UPDATE cb_question_answers SET accepted=TRUE WHERE id=$1 RETURNING *", answer_id)
        section = next((k for k, v in threads.items() if int(v or 0) == int(q["tg_thread_id"] or 0)), "")
        cand = _candidate(q, a, int(head["tg_chat_id"]), section)
        await community_agents.propose(conn, cid, "knowledge_curator", "kb_candidate", cand["title"],
                                       body=cand["body"], payload=cand, dedup_key=f"relay:{q['id']}")
    rep = await soc.give_rep(pool, cid, by_tg, int(a["author_tg"]), "помог ответом на вопрос")
    return {"question_id": q["id"], "community_id": cid, "question": q["question"],
            "share_token": q["share_token"], "author_name": a["author_name"], "author_tg": int(a["author_tg"]),
            "rep": bool(rep.get("ok"))}


def accepted_text(res: dict[str, Any], *, emoji: bool = True) -> str:
    who = f'<a href="tg://user?id={res["author_tg"]}">{html.escape(res["author_name"] or "участник")}</a>'
    return (("✅ " if emoji else "") + f"Вопрос решён, помог ответ: {who}"
            + (", +1 к репутации" if res["rep"] else "") + ".\nКуратор знаний проверит ответ и добавит в базу.")


# ── Вопрос-приглашение ───────────────────────────────────────────────────────

def share_url(bot_username: str, token: str, question: str, *, solved: bool = False) -> str:
    """Ссылка «Поделиться» Telegram: человек сам выбирает, кому её отправить."""
    q = " ".join(question.split())
    q = q if len(q) <= 200 else q[:199] + "…"
    text = f"«{q}»\n" + ("Нашёлся ответ, посмотрите" if solved else "Вы наверняка знаете. Поможете?")
    link = f"https://t.me/{bot_username}?start={START_PREFIX}{token}"
    return f"https://t.me/share/url?url={quote(link, safe='')}&text={quote(text, safe='')}"


async def shared_question(pool: asyncpg.Pool, token: str) -> Optional[dict[str, Any]]:
    """Вопрос по ссылке — только пока владелец держит пересылку включённой."""
    from services import community_ai as cai
    r = await pool.fetchrow(
        """SELECT q.id, q.community_id, q.question, q.status, q.tg_thread_id, q.tg_message_id, q.invite_link,
                  c.title, c.tg_chat_id, c.ai_settings,
                  (SELECT a.text FROM cb_question_answers a WHERE a.question_id=q.id AND a.accepted LIMIT 1) AS answer
           FROM cb_open_questions q JOIN cb_communities c ON c.id=q.community_id
           WHERE q.share_token=$1 AND q.status<>'dismissed' AND c.status<>'archived'""", token)
    if not r:
        return None
    s = cai.merge_settings(r["ai_settings"])
    return dict(r) if s["live_answers"] and s["live_relay"] and s["relay_share"] else None


async def save_invite(pool: asyncpg.Pool, question_id: int, link: str) -> None:
    await pool.execute("UPDATE cb_open_questions SET invite_link=$2 WHERE id=$1", question_id, link)


async def note_visit(pool: asyncpg.Pool, question_id: int, tg_user_id: int, *, was_member: bool) -> None:
    await pool.execute(
        """INSERT INTO cb_question_visits(question_id, tg_user_id, was_member) VALUES($1,$2,$3)
           ON CONFLICT DO NOTHING""", question_id, tg_user_id, was_member)


def guest_text(q: dict[str, Any]) -> str:
    """Что видит пришедший по ссылке. Имён участников здесь нет."""
    title = html.escape(q["title"] or "сообщество")
    head = f"❓ Вопрос из чата «{title}»:\n\n<b>{html.escape(q['question'])}</b>\n\n"
    if q.get("answer"):
        a = q["answer"]
        return head + "✅ Ответ:\n" + html.escape(a if len(a) <= 1500 else a[:1499] + "…") + \
            "\n\nВ чате можно задать свой вопрос."
    return head + "Вас позвали, потому что вы можете знать ответ. Вступите в чат и ответьте реплаем на вопрос."


# ── Экран владельца ──────────────────────────────────────────────────────────

async def list_open(pool: asyncpg.Pool, community_id: int, chat_id: int, *, limit: int = 30) -> dict[str, Any]:
    """Вопросы без ответа, новые сверху, и сколько уже решили сами участники."""
    from services.community_brain import message_link
    rows = await pool.fetch(
        """SELECT q.*, COALESCE((SELECT jsonb_agg(jsonb_build_object('id', a.id, 'author', a.author_name,
                    'text', a.text) ORDER BY a.id) FROM cb_question_answers a WHERE a.question_id=q.id),
                    '[]'::jsonb) AS answers
           FROM cb_open_questions q WHERE q.community_id=$1 AND q.status='open'
           ORDER BY q.created_at DESC, q.id DESC LIMIT $2""", community_id, max(1, min(int(limit), 100)))
    n = await pool.fetchrow(
        """SELECT COUNT(*) FILTER (WHERE status='open') AS open,
                  COUNT(*) FILTER (WHERE status='answered') AS answered
           FROM cb_open_questions WHERE community_id=$1""", community_id)
    # «Вступили» — те, кого на момент перехода в чате не было, а сейчас они там.
    v = await pool.fetchrow(
        """SELECT COUNT(DISTINCT v.tg_user_id) FILTER (WHERE NOT v.was_member) AS guests,
                  COUNT(DISTINCT v.tg_user_id) FILTER (WHERE NOT v.was_member AND m.in_chat) AS joined
           FROM cb_question_visits v JOIN cb_open_questions q ON q.id=v.question_id
           LEFT JOIN cb_members m ON m.community_id=q.community_id AND m.tg_user_id=v.tg_user_id
           WHERE q.community_id=$1""", community_id)
    items = []
    for r in rows:
        ans = r["answers"]
        items.append({"id": r["id"], "question": r["question"], "asker": r["asker_name"],
                      "called": len(r["called_tg"] or []),
                      "answers": json.loads(ans) if isinstance(ans, str) else ans,
                      "link": message_link(chat_id, r["tg_thread_id"], r["tg_message_id"]),
                      "created_at": r["created_at"].isoformat() if isinstance(r["created_at"], datetime) else None})
    return {"items": items, "open": int(n["open"]), "answered": int(n["answered"]),
            "guests": int(v["guests"]), "joined": int(v["joined"])}


async def resolve_by_owner(pool: asyncpg.Pool, community_id: int, question_id: int, *,
                           text: str = "", answer_id: Optional[int] = None) -> dict[str, Any]:
    """Решение владельца: свой ответ или ответ участника — сразу в базу знаний;
    без того и другого вопрос просто убирается из списка."""
    from services import community_brain
    from services import community_society as soc
    text = (text or "").strip()
    async with pool.acquire() as conn, conn.transaction():
        q = await conn.fetchrow(
            """UPDATE cb_open_questions SET status=$3, closed_at=now()
               WHERE id=$1 AND community_id=$2 AND status='open' RETURNING *""",
            question_id, community_id, "answered" if (text or answer_id) else "dismissed")
        if not q:
            raise ValueError("Вопрос уже закрыт")
        if text:
            art = await soc.kb_save(conn, community_id, {"title": q["question"], "body": text, "source": "owner"})
            return {"ok": True, "kb_id": art["id"]}
        if not answer_id:
            return {"ok": True, "kb_id": None}
        a = await conn.fetchrow("UPDATE cb_question_answers SET accepted=TRUE WHERE id=$1 AND question_id=$2 RETURNING *",
                                answer_id, question_id)
        if not a:
            raise ValueError("Ответ не найден")
        chat = await conn.fetchval("SELECT tg_chat_id FROM cb_communities WHERE id=$1", community_id)
        art = await community_brain.save_candidate(conn, community_id, _candidate(q, a, int(chat), ""))
        return {"ok": True, "kb_id": art["id"]}


async def purge(pool: asyncpg.Pool) -> None:
    """Решённые вопросы остаются: ссылки на них продолжают приводить людей."""
    await pool.execute("DELETE FROM cb_open_questions WHERE status<>'answered' AND created_at < now() - make_interval(days => $1)",
                       RETENTION_DAYS)
