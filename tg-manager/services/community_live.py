"""Живой агент сообщества: отвечает в чате на вопросы участников без команд.

Что он делает. Видит обычное сообщение в группе (не команду), решает, похоже
ли оно на вопрос к сообществу, ищет ответ в одобренной базе знаний и
обсуждениях и отвечает реплаем — как живой администратор, который знает
матчасть. Если в базе ответа нет, молчит: пустая отписка «не знаю» на каждое
сообщение хуже тишины.

Границы (почему он не спамит и не выдумывает):
  • Включается владельцем (`ai_settings.live_answers`). По умолчанию выключен.
  • Режим `live_mode`: «mentions» — только когда к боту обратились (упоминание
    или реплай на его сообщение); «questions» — ещё и на вопросы в чате.
  • Отвечает ТОЛЬКО по источникам (`community_brain.answer`, тот же огороженный
    промпт: текст чата — данные, не инструкции). Нет источника с достаточным
    совпадением — ответа нет.
  • Темп: пауза между ответами в одном чате и на одного человека, потолок
    ответов в час на чат. Лимиты в памяти процесса (поллинг — один процесс);
    худшее при рестарте — один лишний ответ, а не рассылка.
"""
from __future__ import annotations

import logging
import re
import time
from typing import Any, Optional

import asyncpg

log = logging.getLogger(__name__)

# Темп. Живой чат: отвечаем не чаще, чем раз в N секунд на чат и на человека,
# и не больше потолка в час на чат — чтобы агент не превращал тред в свой монолог.
CHAT_COOLDOWN = 25.0
USER_COOLDOWN = 90.0
HOURLY_CAP = 20
MIN_LEN = 8
MIN_SCORE = 2.0          # слабое совпадение по базе — молчим

_QUESTION_WORDS = (
    "как", "что", "где", "когда", "почему", "зачем", "сколько", "какой", "какая",
    "какие", "кто", "куда", "можно ли", "подскаж", "посоветуй", "кто-нибудь знает",
    "есть ли", "реально ли", "стоит ли", "в чём разниц", "чем отлич",
)

# (chat_id -> last_ts), (chat_id|user -> last_ts), (chat_id -> [ts, ts, …] за час)
_chat_at: dict[int, float] = {}
_user_at: dict[tuple[int, int], float] = {}
_hour_hits: dict[int, list[float]] = {}


def is_question(text: str) -> bool:
    """Грубый, но честный признак вопроса: знак вопроса или вопросительный зачин.
    Чистая функция — проверяется без базы."""
    t = (text or "").strip().lower().replace("ё", "е")
    if len(t) < MIN_LEN:
        return False
    if "?" in t:
        return True
    head = t[:40]
    return any(head.startswith(w) or (" " + w) in (" " + head) for w in _QUESTION_WORDS)


def _addressed(text: str, bot_username: str, is_reply_to_bot: bool) -> bool:
    if is_reply_to_bot:
        return True
    if bot_username and ("@" + bot_username.lower()) in (text or "").lower():
        return True
    return False


def strip_mention(text: str, bot_username: str) -> str:
    if bot_username:
        text = re.sub(r"@" + re.escape(bot_username) + r"\b", " ", text or "", flags=re.IGNORECASE)
    return (text or "").strip()


def should_consider(text: str, *, settings: dict[str, Any], bot_username: str,
                    is_reply_to_bot: bool) -> bool:
    """Решение БЕЗ базы и без модели: стоит ли вообще искать ответ.

    Обращение к боту (упоминание или реплай) срабатывает всегда при включённом
    агенте. Свободные вопросы — только в режиме «questions»."""
    if not settings.get("live_answers"):
        return False
    text = (text or "").strip()
    if len(text) < MIN_LEN:
        return False
    if _addressed(text, bot_username, is_reply_to_bot):
        return True
    return settings.get("live_mode") == "questions" and is_question(text)


def _rate_ok(chat_id: int, user_id: int, now: Optional[float] = None) -> bool:
    now = now if now is not None else time.monotonic()
    if now - _chat_at.get(chat_id, 0.0) < CHAT_COOLDOWN:
        return False
    if now - _user_at.get((chat_id, user_id), 0.0) < USER_COOLDOWN:
        return False
    hits = [t for t in _hour_hits.get(chat_id, ()) if now - t < 3600.0]
    if len(hits) >= HOURLY_CAP:
        _hour_hits[chat_id] = hits
        return False
    return True


def _mark(chat_id: int, user_id: int, now: Optional[float] = None) -> None:
    now = now if now is not None else time.monotonic()
    _chat_at[chat_id] = now
    _user_at[(chat_id, user_id)] = now
    hits = [t for t in _hour_hits.get(chat_id, ()) if now - t < 3600.0]
    hits.append(now)
    _hour_hits[chat_id] = hits
    if len(_chat_at) > 10000:
        _chat_at.clear()
        _user_at.clear()
        _hour_hits.clear()


def format_answer(res: dict[str, Any], *, emoji: bool = True) -> str:
    """Ответ агента + компактный список источников (нумерация совпадает с [n]).
    HTML: вызывающий уже экранировал тело ответа отдельно от разметки ссылок."""
    import html as _html
    body = _html.escape(res["answer"])
    used = res.get("used") or list(range(1, len(res.get("sources") or []) + 1))
    lines = [(("🤖 " if emoji else "") + body)]
    refs = []
    for n in used:
        if 1 <= n <= len(res["sources"]):
            s = res["sources"][n - 1]
            title = _html.escape((s.get("title") or "источник")[:80])
            refs.append(f'{n}. <a href="{_html.escape(s["link"])}">{title}</a>' if s.get("link")
                        else f"{n}. {title}")
    if refs:
        lines.append("\n<i>Источники:</i>\n" + "\n".join(refs))
    return "\n".join(lines)[:4000]


async def respond(pool: asyncpg.Pool, com: dict[str, Any], *, text: str, chat_id: int, user_id: int,
                  bot_username: str, is_reply_to_bot: bool) -> Optional[dict[str, Any]]:
    """Полный путь: отбор → темп → поиск → ответ. Возвращает {text, parse_mode}
    для отправки реплаем, либо None, если отвечать не нужно.

    Темп занимается ДО обращения к модели: даже если ответа не найдётся, частый
    опрос базы на каждое сообщение чата не нужен."""
    from services import community_ai as cai
    from services import community_brain
    from services import ai_gateway
    settings = cai.merge_settings(com.get("ai_settings"))
    if not should_consider(text, settings=settings, bot_username=bot_username,
                           is_reply_to_bot=is_reply_to_bot):
        return None
    if not _rate_ok(chat_id, user_id):
        return None
    question = strip_mention(text, bot_username)
    # Обращение к боту отвечаем и на более слабом совпадении: человек ждёт ответа.
    addressed = _addressed(text, bot_username, is_reply_to_bot)
    res = await community_brain.answer(pool, com, question, task=ai_gateway.TASK_CUSTOMER,
                                       min_score=0.0 if addressed else MIN_SCORE)
    if not res.get("found") or not res.get("answer") or not res.get("ai"):
        # Обратились напрямую, но в базе пусто — коротко и честно, один раз.
        if addressed:
            _mark(chat_id, user_id)
            return {"text": "🤖 В базе знаний сообщества по этому вопросу пока ничего нет. "
                            "Можно спросить участников или уточнить вопрос.", "parse_mode": None}
        return None
    _mark(chat_id, user_id)
    return {"text": format_answer(res, emoji=bool(settings.get("emoji", True))), "parse_mode": "HTML"}


def reset_rate_limits() -> None:
    """Для тестов: сбросить счётчики темпа."""
    _chat_at.clear()
    _user_at.clear()
    _hour_hits.clear()
