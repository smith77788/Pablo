"""Пульт «Модератора чатов» в личке владельца: тонкие настройки, приветствие,
стоп-слова — без команд в самом чате.

До этого в личке были только тумблеры и пресеты, а порог предупреждений,
наказание, длительность мьюта, время капчи, часы ночного режима, текст
приветствия и стоп-слова менялись только командами в группе (/welcome,
/stopword) или не менялись нигде, кроме мини-аппа. Владелец, который
управляет десятком групп с телефона, не будет печатать команды в каждой.

Модуль чистый (без aiogram): какие значения бывают у настройки, какая
следующая по кругу, как подписать кнопку, как разобрать введённый текст.
Хендлеры — bot/handlers/chat_guard_remote.py.
"""
from __future__ import annotations

import re
from typing import Any

from services import chat_guard as cg

# Настройки, которые переключаются по кругу одной кнопкой: ключ → значения.
# Значения — только разумные; точное число по-прежнему можно задать в мини-аппе.
CYCLES: dict[str, tuple[Any, ...]] = {
    "max_warns": (2, 3, 5),
    "warn_action": ("mute", "kick", "ban"),
    "mute_minutes": (30, 60, 180, 1440),
    "captcha_timeout": (60, 120, 300),
    "captcha_action": ("kick", "ban"),
    "flood_count": (5, 7, 10),
    "night": ((23, 7), (22, 6), (0, 8), (1, 9)),   # пара night_from/night_to
    "night_tz": (2, 3, 4, 5, 0, 1),
    "welcome_ttl": (60, 300, 0),
    "newbie_minutes": (10, 60, 1440),
    "stopwords_action": ("delete", "warn", "mute"),
    "antispam_forward": (False, True),
}

_ACTION = {"mute": "мьют", "kick": "удалить из чата", "ban": "бан",
           "delete": "только удалить", "warn": "предупреждение"}

WELCOME_MAX = 1000
STOPWORD_MAX = 64
STOPWORDS_LIMIT = 300


def _current(settings: dict[str, Any], key: str) -> Any:
    if key == "night":
        return (int(settings.get("night_from", 23)), int(settings.get("night_to", 7)))
    return settings.get(key, cg.DEFAULT_SETTINGS.get(key))


def next_values(settings: dict[str, Any], key: str) -> dict[str, Any]:
    """Следующее значение по кругу → готовые к записи ключи настроек.

    Значение не из круга (задано в мини-аппе или командой) переходит к первому."""
    if key not in CYCLES:
        raise ValueError(f"неизвестная настройка: {key}")
    values = CYCLES[key]
    cur = _current(settings, key)
    nxt = values[(values.index(cur) + 1) % len(values)] if cur in values else values[0]
    if key == "night":
        return {"night_from": nxt[0], "night_to": nxt[1]}
    return {key: nxt}


def _minutes(m: int) -> str:
    m = int(m)
    if m % 1440 == 0:
        return "1 сутки" if m == 1440 else f"{m // 1440} сут."
    if m % 60 == 0:
        return f"{m // 60} ч"
    return f"{m} мин"


def _seconds(s: int) -> str:
    s = int(s)
    return f"{s // 60} мин" if s and s % 60 == 0 else f"{s} с"


def label(settings: dict[str, Any], key: str) -> str:
    """Подпись кнопки: что сейчас стоит. Нажатие — следующее значение."""
    s = settings
    if key == "max_warns":
        return f"⚖️ Предупреждений до наказания: {s.get('max_warns', 3)}"
    if key == "warn_action":
        act = s.get("warn_action", "mute")
        tail = f" на {_minutes(s.get('mute_minutes', 60))}" if act == "mute" else ""
        return f"🔨 Наказание: {_ACTION.get(act, act)}{tail}"
    if key == "mute_minutes":
        return f"🔇 Мьют по умолчанию: {_minutes(s.get('mute_minutes', 60))}"
    if key == "captcha_timeout":
        return f"⏱ На капчу: {_seconds(s.get('captcha_timeout', 120))}"
    if key == "captcha_action":
        return f"🤖 Не прошёл капчу: {_ACTION.get(s.get('captcha_action', 'kick'), '')}"
    if key == "flood_count":
        return f"🌊 Флуд: {s.get('flood_count', 7)} сообщ. за {s.get('flood_window', 10)} с"
    if key == "night":
        f, t = _current(s, "night")
        return f"🌙 Ночь: {int(f):02d}:00–{int(t):02d}:00"
    if key == "night_tz":
        return f"🕒 Часовой пояс ночи: UTC{int(s.get('night_tz', 3)):+d}"
    if key == "welcome_ttl":
        ttl = int(s.get("welcome_ttl", 60) or 0)
        return "🗑 Приветствие не удаляется" if ttl == 0 else f"🗑 Приветствие удаляется через {_seconds(ttl)}"
    if key == "newbie_minutes":
        return f"🔒 Новички без медиа: {_minutes(s.get('newbie_minutes', 10))}"
    if key == "stopwords_action":
        return f"🤬 За стоп-слово: {_ACTION.get(s.get('stopwords_action', 'delete'), '')}"
    if key == "antispam_forward":
        return f"{'✅' if s.get('antispam_forward') else '↪️'} Без пересылок"
    raise ValueError(f"неизвестная настройка: {key}")


def toast(settings: dict[str, Any], key: str) -> str:
    """Подтверждение после нажатия — то же, что теперь написано на кнопке."""
    if key == "antispam_forward":
        return "Без пересылок: " + ("включено ✅" if settings.get(key) else "выключено")
    return re.sub(r"^\W+\s*", "", label(settings, key))


def welcome_screen_text(chat_title: str, settings: dict[str, Any]) -> str:
    title = f"«{chat_title}»" if chat_title else "чата"
    text = settings.get("welcome_text")
    lines = [f"👋 Приветствие новичков {title}"]
    if text:
        lines += ["Сейчас:", str(text)[:WELCOME_MAX]]
    else:
        lines.append("Сейчас выключено.")
    lines.append("В тексте можно писать {name} — имя новичка и {chat} — название чата.")
    return "\n\n".join(lines)


def clean_welcome(raw: str) -> str:
    """Текст приветствия от владельца. ValueError — с понятной причиной."""
    text = (raw or "").strip()
    if not text:
        raise ValueError("Пустое приветствие не сохраняю. Пришлите текст одним сообщением.")
    if len(text) > WELCOME_MAX:
        raise ValueError(f"Слишком длинно: {len(text)} знаков, можно до {WELCOME_MAX}.")
    return text


def parse_stopwords(raw: str) -> list[str]:
    """Слова и фразы через запятую или с новой строки → нижний регистр, без
    повторов, длиной до STOPWORD_MAX. ValueError, если не осталось ни одного."""
    out: list[str] = []
    for part in re.split(r"[,\n;]+", raw or ""):
        w = " ".join(part.strip().lower().split())
        if w and len(w) <= STOPWORD_MAX and w not in out:
            out.append(w)
    if not out:
        raise ValueError("Не нашёл ни одного слова. Пришлите слова через запятую.")
    return out


def merge_stopwords(current: list[str] | None, new: list[str]) -> tuple[list[str], int]:
    """Добавить новые слова к списку. → (список, сколько реально добавлено)."""
    words = list(current or [])
    added = 0
    for w in new:
        if w not in words and len(words) < STOPWORDS_LIMIT:
            words.append(w)
            added += 1
    return words, added


def stopwords_screen_text(chat_title: str, settings: dict[str, Any]) -> str:
    title = f"«{chat_title}»" if chat_title else "чата"
    words = list(settings.get("stopwords") or [])
    lines = [f"🤬 Стоп-слова {title}: {len(words)}"]
    if words:
        shown = ", ".join(words[:40])
        more = f" и ещё {len(words) - 40}" if len(words) > 40 else ""
        lines.append(shown + more)
    else:
        lines.append("Список пуст.")
    lines.append("Сообщение со стоп-словом я удаляю. Отдельное слово ловится целиком, "
                 "фраза — где угодно в тексте.")
    return "\n\n".join(lines)


def warnings_screen_text(chat_title: str, rows: list[dict[str, Any]], total: int) -> str:
    title = f"«{chat_title}»" if chat_title else "чата"
    if not rows:
        return f"📋 Предупреждения {title}\n\nСейчас ни у кого нет предупреждений."
    lines = [f"📋 Предупреждения {title}: {total} чел."]
    lines += [f"• id {r['user_id']} — {r['warns']}" for r in rows]
    if total > len(rows):
        lines.append(f"Показаны первые {len(rows)} из {total}. Весь список — в мини-аппе.")
    lines.append("Нажмите «Снять», чтобы обнулить предупреждения человека.")
    return "\n".join(lines)
