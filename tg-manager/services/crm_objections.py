"""Возражение в оффер: в чём чаще всего сомневаются клиенты бота-продавца.

ЗАЧЕМ. Клиенты пишут одно и то же: «дорого», «долго везти», «нет моего
размера», «я подумаю», «а это не развод?». Каждое такое сомнение — повод
ответить на него заранее, прямо в предложении. Здесь реплики клиентов за
30 дней раскладываются по пяти темам, и в недельной сводке появляется
строка: какая тема встречается чаще всего и одна простая идея, как снять
это сомнение в своём ответе с ценой.

ПРАВИЛА.
* Только диалоги бота-продавца самого бизнеса (bot_sales_dialogs) — люди,
  которые написали боту сами. Диалоги, где было движение за 30 дней.
* Только реплики клиента (role = 'user'); ответы бота не в счёт.
* Считаем диалоги, а не сообщения: клиент, написавший «дорого» три раза, —
  один диалог.
* Строка — только если главная тема есть хотя бы в 5 диалогах.
* Без ИИ: только регулярные выражения и счёт. Клиентам ничего не уходит,
  идея — подсказка владельцу.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Iterable, Optional

log = logging.getLogger(__name__)

LOOKBACK_DAYS = 30
MIN_DIALOGS = 5
MAX_DIALOGS = 2000

# Порядок важен: при равенстве счёта выше та тема, что раньше в списке.
_TOPICS: list[tuple[str, str, str]] = [
    ("price", "дорого",
     r"\bдорог(?:о|овато|ова|ая|ие|ий|ой|ую|ущ\w*)?\b|дешевл|\bскидк|\bсбавьте|\bуступите"),
    ("delivery", "доставка",
     r"\bдоставк|\bдоставят\b|когда\s+привез|когда\s+прив[её]з|когда\s+прид[её]т|"
     r"долго\s+(?:ид[её]т|ехать|ждать|везти|доставля)|\bдалеко\b|самовывоз"),
    ("size", "размер/вариант",
     r"\bнет\s+(?:\w+\s+)?размер|\bне\s+мой\s+размер|"
     r"\bдруг(?:ой|ого|ом|ие|их|ая|ую)\s+(?:цвет|размер|вариант|модел)|маломер|большемер"),
    ("think", "подумаю",
     r"\bподумаю\b|\bподумать\b|\bпосоветуюсь\b|\bпосоветоваться\b|"
     r"(?:позже|потом)\s+напишу|напишу\s+(?:позже|потом)|вернусь\s+позже"),
    ("trust", "доверие",
     r"\bотзыв|\bгаранти|\bа\s+точно\b|\bразвод\b|\bразводит|\bобман|мошенн|"
     r"\bпредоплат|\bвозврат"),
]
_RX = {key: re.compile(rx, re.IGNORECASE) for key, _, rx in _TOPICS}
NAMES = {key: name for key, name, _ in _TOPICS}
_ORDER = [key for key, _, _ in _TOPICS]

# Одна честная идея на тему: что можно сказать сразу, в ответе с ценой.
IDEAS = {
    "price": "покажите, что входит в цену, или предложите вариант подешевле.",
    "delivery": "укажите срок и стоимость доставки сразу в ответе с ценой.",
    "size": "спросите размер и цвет до того, как называть цену.",
    "think": "предложите придержать товар до завтра.",
    "trust": "добавьте отзывы и условия возврата в ответ с ценой.",
}

_SQL = f"""
SELECT history FROM bot_sales_dialogs
 WHERE owner_id = $1 AND last_at > NOW() - INTERVAL '{LOOKBACK_DAYS} days'
 ORDER BY last_at DESC
 LIMIT {MAX_DIALOGS}
"""


def topics(text) -> set[str]:
    """Темы сомнений в одной реплике клиента. ЧИСТАЯ."""
    if not isinstance(text, str) or not text.strip():
        return set()
    return {key for key, rx in _RX.items() if rx.search(text)}


def _messages(history) -> list:
    """history из базы: список, JSON-строка или дважды закодированная строка. ЧИСТАЯ."""
    for _ in range(2):
        if isinstance(history, (str, bytes)):
            try:
                history = json.loads(history)
            except (ValueError, TypeError):
                return []
    return history if isinstance(history, list) else []


def count(dialogs: Iterable) -> dict[str, int]:
    """Сколько разных диалогов затронули каждую тему (только реплики клиента). ЧИСТАЯ."""
    out: dict[str, int] = {}
    for history in dialogs:
        found: set[str] = set()
        for m in _messages(history):
            if isinstance(m, dict) and m.get("role") == "user":
                found |= topics(m.get("content"))
        for key in found:
            out[key] = out.get(key, 0) + 1
    return out


def _dialogs_word(n: int) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return "диалог"
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return "диалога"
    return "диалогов"


def line(counts: dict) -> Optional[str]:
    """Строка сводки или None, если главная тема реже MIN_DIALOGS. ЧИСТАЯ."""
    ranked = sorted(((int(n), k) for k, n in (counts or {}).items() if k in NAMES and int(n) > 0),
                    key=lambda x: (-x[0], _ORDER.index(x[1])))
    if not ranked or ranked[0][0] < MIN_DIALOGS:
        return None
    n1, top = ranked[0]
    parts = [f"{NAMES[top]} — {n1} {_dialogs_word(n1)}"]
    if len(ranked) > 1:
        n2, second = ranked[1]
        parts.append(f"{NAMES[second]} — {n2}")
    return ("🧩 Чаще всего сомневаются: " + ", ".join(parts)
            + ". Идея для предложения: " + IDEAS[top])


async def report(pool, owner_id: int) -> dict[str, int]:
    """Счёт тем по диалогам бота-продавца владельца за 30 дней."""
    rows = await pool.fetch(_SQL, int(owner_id))
    return count(r["history"] for r in rows)
