"""Сторож ИИ для живых клиентов: заметить, что модели перестали отвечать.

ЗАЧЕМ. 16.12 все провайдеры падали разом (ключ OpenRouter не принят, на
счёте Anthropic нет денег, модель Gemini снята), а клиенты продавца
получали запасную фразу «дайте секунду, уточню». Узнать об этом было не от
кого: ошибки оседали только в логах.

Сторож считает подряд идущие неудачи ответа живому клиенту
(ai_gateway.TASK_CUSTOMER; упор в тарифный лимит владельца не в счёт — это
не поломка). После ALERT_AFTER неудач подряд админы платформы получают одно
сообщение с причинами по провайдерам, когда ИИ оживает — второе. Состояние
в памяти процесса: после рестарта счёт начинается заново, а повтор того же
алерта гасит notify_dedup_ok (переживает рестарт).
"""
from __future__ import annotations

import html
import logging
import re
import time

log = logging.getLogger(__name__)

ALERT_AFTER = 3            # неудач подряд до тревоги
REPEAT_S = 3 * 3600        # не чаще раза в 3 часа на админа
KEY_DOWN = "ai_watch:down"
KEY_UP = "ai_watch:up"

_state: dict = {"streak": 0, "errors": [], "since": None, "alerted": False,
                "recovered": False}

# Причина по тексту ошибки провайдера: первая подходящая.
_REASONS = (
    (re.compile(r"нет средств|credit balance|insufficient|billing|quota exceeded",
                re.I), "на счёте нет денег"),
    (re.compile(r"\b401\b|\b403\b|Authentication|PermissionDenied|invalid.{0,10}key|"
                r"User not found", re.I), "ключ не принят"),
    (re.compile(r"\b404\b|NotFound|No endpoints|not found", re.I), "модель снята или не найдена"),
    (re.compile(r"\b429\b|RateLimit|на паузе по лимиту", re.I), "упёрлись в лимит запросов"),
    (re.compile(r"Timeout|timed out", re.I), "не успел ответить"),
    (re.compile(r"нет провайдеров|openai lib", re.I), "не настроен"),
)


def reason_of(error: str) -> str:
    """Человеческая причина одной ошибки. ЧИСТАЯ."""
    for rx, label in _REASONS:
        if rx.search(error or ""):
            return label
    return "другая ошибка"


def summarize(errors: list[str]) -> list[str]:
    """«провайдер: причина» без повторов, в порядке появления. ЧИСТАЯ.

    Ошибка шлюза выглядит как «groq/openai/gpt-oss-120b: RateLimitError: …»:
    провайдер — всё до первой косой черты."""
    seen: dict[str, list[str]] = {}
    for err in errors or []:
        head = (err or "").split(":", 1)[0]
        prov = head.split("/", 1)[0].strip() or "шлюз"
        reason = reason_of(err)
        bucket = seen.setdefault(prov, [])
        if reason not in bucket:
            bucket.append(reason)
    return [f"{prov}: {', '.join(reasons)}" for prov, reasons in seen.items()]


def note(ok: bool, errors: list[str] | None = None, *, limited: bool = False) -> None:
    """Итог одного ответа живому клиенту (зовёт ai_gateway.chat). ЧИСТАЯ по сути:
    только память процесса, без сети и базы."""
    if limited:
        return
    if ok:
        if _state["alerted"]:
            _state["recovered"] = True
        _state.update(streak=0, errors=[], since=None, alerted=False)
        return
    if not _state["streak"]:
        _state["since"] = time.time()
    _state["streak"] += 1
    _state["errors"] = list(errors or [])[-12:]


def is_down() -> bool:
    return _state["streak"] >= ALERT_AFTER


def down_text() -> str:
    """Текст тревоги админам (HTML). ЧИСТАЯ относительно состояния."""
    mins = int((time.time() - (_state["since"] or time.time())) // 60)
    lines = ["<b>🚨 ИИ не отвечает клиентам</b>",
             f"Подряд без ответа: {_state['streak']}"
             + (f", первая неудача {mins} мин назад" if mins else ""),
             "", "Что говорят провайдеры:"]
    lines += (["— " + html.escape(s) for s in summarize(_state["errors"])]
              or ["— ни один провайдер ИИ не настроен"])
    lines += ["", "Пока ИИ молчит, продавцы передают клиентов людям: владельцы "
              "получают их в «Пульт продаж»."]
    return "\n".join(lines)


async def _send(pool, http, key: str, text: str) -> int:
    from bot.utils.subscription import platform_alert_recipients
    from database import db
    from services import bot_api
    try:
        from config import BOT_TOKEN
    except Exception:
        return 0
    if not BOT_TOKEN:
        return 0
    sent = 0
    for aid in await platform_alert_recipients(pool):
        if not await db.notify_dedup_ok(pool, int(aid), key, REPEAT_S):
            continue
        try:
            data = await bot_api._call(http, BOT_TOKEN, "sendMessage", chat_id=int(aid),
                                       text=text, parse_mode="HTML")
        except Exception:
            log.warning("ai_watch: тревога админу %s не ушла", aid)
            continue
        sent += 1 if (data or {}).get("ok") else 0
    return sent


async def sweep(pool, http) -> dict:
    """Один проход (из пульта продаж): тревога, если ИИ лёг, и отбой, когда ожил."""
    out = {"down": 0, "up": 0}
    if is_down() and not _state["alerted"]:
        # Помечаем и при неудаче отправки: повтор того же алерта и так гасит
        # notify_dedup_ok, а лог не должен кричать каждые 5 минут.
        _state["alerted"] = True
        out["down"] = await _send(pool, http, KEY_DOWN, down_text())
        log.error("ai_watch: ИИ не отвечает клиентам (%d подряд): %s",
                  _state["streak"], "; ".join(summarize(_state["errors"])))
    if _state["recovered"]:
        _state["recovered"] = False
        out["up"] = await _send(pool, http, KEY_UP,
                                "<b>✅ ИИ снова отвечает клиентам</b>")
    return out
