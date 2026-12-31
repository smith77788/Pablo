"""Ответ потоком: клиент видит ответ сразу и как он дописывается.

Боль, ради которой это сделано: кто ответил первым, тот и продал. Пока модель
думает, у клиента в чате пусто или крутится «печатает…», и это 3–8 секунд
тишины на каждом вопросе. Люди за это время уходят к тому, кто ответил.

Telegram с Bot API 10.0 умеет `sendMessageDraft`: бот кладёт в чат ВРЕМЕННЫЙ
черновик, который виден получателю и обновляется с анимацией. Черновик живёт
около 30 секунд и сам исчезает — он НЕ сообщение. Поэтому правило модуля
одно: черновик никогда не заменяет ответ. Настоящее сообщение уходит всегда,
как уходило раньше; черновик только убирает ожидание.

Что делает модуль:
  * `thinking()` — пустой черновик сразу, как пришёл вопрос: клиент видит,
    что ответ готовится, в первые же миллисекунды.
  * `reveal()` — готовый текст открывается кусками, как будто его печатают.
    Одинаковый `draft_id` заставляет Telegram анимировать дописывание.

Чего модуль НЕ делает: не тянет текст из модели по токенам — ни один наш
провайдер не отдаёт поток (`services/ai_gateway.chat` возвращает ответ
целиком). Поэтому «дописывание» честное по ощущению, но не по источнику: это
открытие уже готового текста. Когда у шлюза появится поток, сюда достаточно
передавать куски по мере их прихода — вызовы те же.

Безопасность и бережность:
  * рубильник платформы `draft_stream` (мини-апп, CRM → «Сегодня»);
  * метод молодой: если Telegram его не знает, модуль запоминает это для
    токена и больше не зовёт — ни одного лишнего запроса;
  * ни одно исключение наружу не выходит: черновик — украшение, а не доставка.
"""
from __future__ import annotations

import asyncio
import logging
import time

log = logging.getLogger(__name__)

SWITCH = "DRAFT_STREAM_ENABLED"

#: Предел текста черновика — тот же, что у сообщения.
MAX_TEXT = 4096
#: Сколько шагов анимации показываем, пока открываем готовый ответ.
STEPS = 3
#: Пауза между шагами, сек. Короче — мельтешит, длиннее — теряется смысл.
PACE = 0.45
#: Черновик живёт у Telegram около 30 секунд; дольше тянуть нечего.
LIFETIME_S = 30.0

#: токены, для которых Telegram не знает метода (не зовём их больше)
_UNSUPPORTED: set[str] = set()
_NOT_FOUND_MARKS = ("method not found", "unknown method", "not found")


def enabled() -> bool:
    """Включён ли «ответ потоком» на платформе."""
    from services import platform_switches
    return platform_switches.on(SWITCH)


def draft_id_for(chat_id: int) -> int:
    """Ненулевой идентификатор черновика для ОДНОГО ответа.

    Один и тот же id — одна анимация: Telegram дописывает текст, а не кладёт
    рядом новый черновик. Поэтому id считается один раз на ход диалога и
    передаётся во все вызовы этого хода.
    """
    raw = (int(chat_id) & 0xFFFFFF) * 1000 + int(time.time() * 10) % 1000
    return raw or 1


def _mark_unsupported(token: str, res: dict | None) -> bool:
    """Telegram не знает метода → запомнить и больше не звать. True — не знает."""
    if not isinstance(res, dict) or res.get("ok"):
        return False
    desc = str(res.get("description") or "").lower()
    code = res.get("error_code")
    if code in (404, 400) and any(m in desc for m in _NOT_FOUND_MARKS):
        _UNSUPPORTED.add(token)
        log.info("draft_stream: Telegram не знает sendMessageDraft — выключаю для токена")
        return True
    return False


def supported(token: str) -> bool:
    """Пробовали ли уже и получили отказ «нет такого метода»."""
    return token not in _UNSUPPORTED


async def _draft(http, token: str, chat_id: int, draft_id: int, text: str | None) -> bool:
    """Один вызов sendMessageDraft. Никогда не кидает."""
    if not supported(token):
        return False
    from services import bot_api
    try:
        res = await bot_api._call(
            http, token, "sendMessageDraft",
            chat_id=int(chat_id), draft_id=int(draft_id),
            text=(text or "")[:MAX_TEXT])
    except Exception:
        log.debug("draft_stream: черновик не ушёл chat=%s", chat_id, exc_info=True)
        return False
    if _mark_unsupported(token, res):
        return False
    return bool((res or {}).get("ok"))


async def thinking(http, token: str, chat_id: int, draft_id: int) -> bool:
    """Пустой черновик: у клиента сразу появляется «Думаю…».

    Зовётся В МОМЕНТ прихода вопроса, до модели: именно эти секунды клиент и
    ждёт. Пустой текст — договорённость Telegram о таком черновике.
    """
    if not enabled():
        return False
    return await _draft(http, token, chat_id, draft_id, "")


def steps_of(text: str, steps: int = STEPS) -> list[str]:
    """Нарастающие куски текста по границам слов. ЧИСТАЯ.

    Последний кусок — весь текст: его видит клиент перед тем, как придёт
    настоящее сообщение, поэтому обрывать на полуслове нельзя.
    """
    body = (text or "").strip()[:MAX_TEXT]
    if not body:
        return []
    n = max(1, int(steps))
    words = body.split(" ")
    if len(words) <= n:
        return [body]
    out: list[str] = []
    for i in range(1, n):
        upto = max(1, round(len(words) * i / n))
        out.append(" ".join(words[:upto]))
    out.append(body)
    # Повторы Telegram'у не нужны: одинаковый текст — лишний запрос.
    seen: list[str] = []
    for part in out:
        if not seen or part != seen[-1]:
            seen.append(part)
    return seen


async def reveal(http, token: str, chat_id: int, draft_id: int, text: str, *,
                 steps: int = STEPS, pace: float = PACE, sleeper=None) -> int:
    """Открыть готовый ответ кусками. Возвращает число показанных кусков.

    Пауза — только МЕЖДУ кусками: после последнего ждать нечего, сразу уходит
    настоящее сообщение. Так ответ не приходит позже, чем раньше: общее время
    до сообщения прежнее (его держала пауза «печатает…»), но клиент всё это
    время читает текст, а не смотрит на троеточие.
    """
    if not enabled() or not supported(token):
        return 0
    parts = steps_of(text, steps)
    if not parts:
        return 0
    nap = sleeper or asyncio.sleep
    shown = 0
    started = time.monotonic()
    for i, part in enumerate(parts):
        if time.monotonic() - started > LIFETIME_S:
            break                      # черновик уже протух — дальше нет смысла
        if not await _draft(http, token, chat_id, draft_id, part):
            break
        shown += 1
        if i < len(parts) - 1:
            try:
                await nap(max(0.0, float(pace)))
            except Exception:
                break
    return shown
