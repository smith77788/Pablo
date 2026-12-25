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
    "какие", "каким", "каких", "какое", "кто", "куда", "откуда", "чем", "можно ли",
    "подскаж", "посоветуй", "кто-нибудь знает", "кто нибудь знает", "есть ли",
    "реально ли", "стоит ли", "нужно ли", "надо ли", "в чем разниц", "чем отлич",
)

# Слова в начале фразы, после которых вопрос всё ещё «в начале»: «ребята, как…»,
# «а где…». Без знака вопроса вопросительное слово должно стоять первым — иначе
# «Задайте какой-то вопрос…» или «Напишите, что думаете» читались как вопросы
# из-за слова «какой»/«что» в середине.
_LEAD_FILLERS = {"а", "и", "но", "ну", "так", "вот", "слушайте", "ребят", "ребята", "народ", "коллеги",
                 "друзья", "всем", "привет", "здравствуйте", "добрый", "день", "вечер", "утро",
                 "подскажите", "скажите", "пожалуйста"}

# Призывы к участникам: объявления и просьбы к людям, а не вопрос к справочной.
# Даже со знаком вопроса («Давайте протестируем?») бот на них не отвечает.
_CALLS_TO_PEOPLE = ("задайте", "задавайте", "давайте", "поделитесь", "делитесь", "представьтесь",
                    "отметьтесь", "отпишитесь", "голосуйте", "проголосуйте", "присоединяйтесь",
                    "заходите", "приходите", "напоминаю", "внимание", "объявление", "анонс",
                    "напишите", "пишите", "расскажите о себе", "знакомьтесь", "приветствуем")


def _words(t: str) -> list[str]:
    return re.findall(r"[a-zа-я0-9-]+", t)


# (chat_id -> last_ts), (chat_id|user -> last_ts), (chat_id -> [ts, ts, …] за час)
_chat_at: dict[int, float] = {}
_user_at: dict[tuple[int, int], float] = {}
_hour_hits: dict[int, list[float]] = {}


def is_question(text: str) -> bool:
    """Похоже ли сообщение на вопрос к справочной сообщества.

    Призыв к участникам («Задайте…», «Давайте…», «Напишите…») — не вопрос.
    Знак вопроса — вопрос. Без знака — только если фраза НАЧИНАЕТСЯ с
    вопросительного слова (допускаются обращение и вводные слова перед ним).
    Чистая функция — проверяется без базы."""
    t = (text or "").strip().lower().replace("ё", "е")
    if len(t) < MIN_LEN:
        return False
    words = _words(t)
    if not words:
        return False
    if any(t.startswith(c) for c in _CALLS_TO_PEOPLE):
        return False
    if "?" in t:
        return True
    i = 0
    while i < len(words) - 1 and words[i] in _LEAD_FILLERS:
        i += 1
    rest = " ".join(words[i:])
    return any(rest == w or rest.startswith(w + " ") or rest.startswith(w + "-") or
               (w.endswith(("подскаж", "посоветуй", "разниц", "отлич")) and rest.startswith(w))
               for w in _QUESTION_WORDS) or words[0] in ("подскажите", "посоветуйте")


def _addressed(text: str, bot_username: str, is_reply_to_bot: bool) -> bool:
    if is_reply_to_bot:
        return True
    if bot_username and ("@" + bot_username.lower()) in (text or "").lower():
        return True
    return False


def explicit_reply(message: Any) -> Any:
    """Сообщение, на которое человек действительно ответил, или None.

    В теме форума Telegram ставит в `reply_to_message` служебное «тема создана»,
    даже когда человек ни на что не отвечал. Темы сообщества создаёт сам бот, и
    без этой проверки КАЖДОЕ сообщение в любой теме выглядело реплаем боту: живой
    агент отвечал на всё подряд, а /trust, /rep, /intro, /order брали автором
    «ответа» бота-создателя темы вместо участника."""
    r = getattr(message, "reply_to_message", None)
    if not r:
        return None
    if getattr(r, "forum_topic_created", None) is not None:
        return None
    if getattr(message, "is_topic_message", False) and r.message_id == getattr(message, "message_thread_id", None):
        return None
    return r


def replied_to_bot(message: Any, bot_username: str) -> bool:
    """Ответил ли человек на сообщение бота (корень темы форума — не ответ)."""
    r = explicit_reply(message)
    if not r or not bot_username:
        return False
    u = getattr(r, "from_user", None)
    return bool(u and u.is_bot and (u.username or "").lower() == bot_username.lower())


def replied_to_person(message: Any) -> bool:
    """Реплай другому участнику (служебное «тема создана» — не реплай)."""
    u = getattr(explicit_reply(message), "from_user", None)
    return bool(u and not u.is_bot)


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
    # Нет записи — ответа ещё не было. Отсчёт от 0.0 молча глушил живые ответы,
    # пока часы monotonic (время с загрузки машины) меньше паузы: свежий
    # контейнер или CI-раннер первые 90 секунд не отвечал никому.
    last_chat = _chat_at.get(chat_id)
    if last_chat is not None and now - last_chat < CHAT_COOLDOWN:
        return False
    last_user = _user_at.get((chat_id, user_id))
    if last_user is not None and now - last_user < USER_COOLDOWN:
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


def format_answer(res: dict[str, Any], *, emoji: bool = True) -> list[str]:
    """Ответ агента + компактный список источников (нумерация совпадает с [n]).

    Возвращает список сообщений: длинный ответ не обрезается, а продолжается в
    следующем сообщении (раньше всё резалось срезом [:4000] — посреди слова, а
    то и посреди HTML-тега, и Telegram отказывался отправлять). Тело ответа
    режется до экранирования, источники идут последним блоком."""
    import html as _html

    from services.community_brain import TG_LIMIT, pack_messages, split_plain
    used = res.get("used") or list(range(1, len(res.get("sources") or []) + 1))
    refs = []
    for n in used:
        if 1 <= n <= len(res["sources"]):
            s = res["sources"][n - 1]
            title = _html.escape((s.get("title") or "источник")[:80])
            refs.append(f'{n}. <a href="{_html.escape(s["link"])}">{title}</a>' if s.get("link")
                        else f"{n}. {title}")
    prefix = "🤖 " if emoji else ""
    pieces = split_plain(res["answer"], TG_LIMIT - 20)
    blocks = [(prefix if i == 0 else "") + _html.escape(p) for i, p in enumerate(pieces)]
    if refs:
        blocks.append("<i>Источники:</i>\n" + "\n".join(refs))
    return pack_messages(blocks, TG_LIMIT, sep="\n\n")


async def respond(pool: asyncpg.Pool, com: dict[str, Any], *, text: str, chat_id: int, user_id: int,
                  bot_username: str, is_reply_to_bot: bool,
                  message_id: Optional[int] = None,
                  in_dialog: bool = False) -> Optional[dict[str, Any]]:
    """Полный путь: отбор → темп → поиск → ответ. Возвращает {text, parts,
    parse_mode}: `parts` — сообщения по порядку (длинный ответ не режется), `text`
    — они же одной строкой. None, если отвечать не нужно.

    `message_id` — само входящее сообщение: оно уже сохранено в обсуждения и не
    должно найтись как источник ответа на себя.

    При включённой эстафете (`live_relay`) вопрос без ответа в базе возвращается
    как {relay: вопрос, addressed}: звать участников — дело `community_relay`.
    `in_dialog` — реплай другому человеку: в чужой разговор эстафета не лезет.

    Темп занимается ДО обращения к модели: даже если ответа не найдётся, частый
    опрос базы на каждое сообщение чата не нужен."""
    from services import ai_gateway, community_brain
    from services import community_ai as cai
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
                                       min_score=0.0 if addressed else MIN_SCORE,
                                       exclude_message_id=message_id)
    # Модель не сослалась ни на один источник — значит, ответа в них нет
    # («в источниках ответа нет»). На свободный вопрос в чате тогда молчим.
    grounded = bool(res.get("used"))
    if not res.get("found") or not res.get("answer") or not res.get("ai") or (not addressed and not grounded):
        # Сбой модели — не «ответа нет»: людей из-за него не зовём.
        no_answer = not res.get("found") or (res.get("ai") and not grounded)
        if settings.get("live_relay") and no_answer and (addressed or not in_dialog):
            _mark(chat_id, user_id)
            return {"relay": question, "addressed": addressed}
        # Обратились напрямую, но в базе пусто — коротко и честно, один раз.
        if addressed:
            _mark(chat_id, user_id)
            if res.get("found") and not res.get("ai"):
                msg = "🤖 В базе есть подходящие материалы, но локальная модель сейчас недоступна."
            else:
                msg = ("🤖 В базе знаний сообщества по этому вопросу пока ничего нет. "
                       "Можно спросить участников или уточнить вопрос.")
            return {"text": msg, "parts": [msg], "parse_mode": None}
        return None
    _mark(chat_id, user_id)
    parts = format_answer(res, emoji=bool(settings.get("emoji", True)))
    return {"text": "\n\n".join(parts), "parts": parts, "parse_mode": "HTML"}


def reset_rate_limits() -> None:
    """Для тестов: сбросить счётчики темпа."""
    _chat_at.clear()
    _user_at.clear()
    _hour_hits.clear()
