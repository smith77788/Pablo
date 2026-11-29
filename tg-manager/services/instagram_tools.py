"""Локальный редактор Instagram: текст, хронометраж, метрики и ссылки.

Адаптированы идеи instagram-agent-skill и каталог Sherlock (MIT).
Источники и точные версии: third_party/instagram_tools_sources.json.
Никаких запросов к площадкам, отправок или объединения идентичностей.
"""
from __future__ import annotations

import math
import re

TEXT_MAX = 20000
ROW_MAX = 100
BEAT_MAX = 200
_WORD = re.compile(r"[^\W_]+(?:['’\-][^\W_]+)*", re.UNICODE)
_TAG = re.compile(r"(?<!\w)#(\w+)", re.UNICODE)
_MENTION = re.compile(r"(?<!\w)@([A-Za-z0-9_.]+)")
_USERNAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}")
# Только прямые публичные ссылки из pinned Sherlock; urlProbe не используется.
PLATFORMS = {
    "instagram": ("Instagram", "https://instagram.com/{}"),
    "telegram": ("Telegram", "https://t.me/{}"),
    "twitter": ("X / Twitter", "https://x.com/{}"),
    "youtube": ("YouTube", "https://www.youtube.com/@{}"),
    "tiktok": ("TikTok", "https://www.tiktok.com/@{}"),
    "github": ("GitHub", "https://www.github.com/{}"),
    "reddit": ("Reddit", "https://www.reddit.com/user/{}"),
    "pinterest": ("Pinterest", "https://www.pinterest.com/{}/"),
    "twitch": ("Twitch", "https://www.twitch.tv/{}"),
    "medium": ("Medium", "https://medium.com/@{}"),
    "patreon": ("Patreon", "https://www.patreon.com/{}"),
    "soundcloud": ("SoundCloud", "https://soundcloud.com/{}"),
}


def _text(value, label="Текст", maximum=TEXT_MAX, *, optional=False):
    if not isinstance(value, str) or len(value) > maximum:
        raise ValueError(f"{label}: нужен текст до {maximum} символов")
    if any(ord(c) == 0 or 0xD800 <= ord(c) <= 0xDFFF for c in value):
        raise ValueError(f"{label}: недопустимые символы")
    if not optional and not value.strip():
        raise ValueError(f"{label}: заполните поле")
    return value


def _number(value, label, minimum=0, maximum=10**12):
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not minimum <= value <= maximum or not math.isfinite(value)):
        raise ValueError(f"{label}: нужно число от {minimum} до {maximum}")
    return value


def caption(data):
    text = _text(data.get("text"))
    keywords = data.get("keywords", [])
    if not isinstance(keywords, list) or len(keywords) > 20:
        raise ValueError("Допустимо до 20 ключевых фраз")
    keywords = [_text(k, "Ключевая фраза", 100).casefold() for k in keywords]
    visible = text[:125]
    tags = ["#" + s for s in _TAG.findall(text)]
    mentions = ["@" + s for s in _MENTION.findall(text)]
    first = text.splitlines()[0]
    missing = [k for k in keywords if k not in text.casefold()]
    checks = [
        {"check": "length", "status": "FAIL" if len(text) > 2200 else "PASS",
         "detail": f"Длина: {len(text)} из 2200 символов"},
        {"check": "first_line", "status": "WARN" if not first.strip() or len(first) > 125 else "PASS",
         "detail": "Проверьте, понятна ли первая строка в коротком предпросмотре"},
        {"check": "hashtags", "status": "WARN" if len(tags) > 5 else "PASS",
         "detail": f"Хештегов: {len(tags)}. Рекомендуем до 5 точных тегов; это редакторская рекомендация"},
        {"check": "keywords", "status": "WARN" if missing else "PASS",
         "detail": "Нет ключевых фраз: " + ", ".join(missing) if missing else "Ключевые фразы найдены"},
        {"check": "links", "status": "WARN" if re.search(r"https?://|www\.", text, re.IGNORECASE) else "PASS",
         "detail": "Проверьте, удобно ли читателю перейти по ссылкам из подписи"},
    ]
    return {"characters": len(text), "limit": 2200, "visible": visible,
            "truncate_at": 125, "truncated": len(text) > 125,
            "preview_note": "Примерный предпросмотр: видимое число символов зависит от устройства и оформления",
            "hashtags": tags, "mentions": mentions, "checks": checks,
            "verdict": "FIX" if len(text) > 2200 else (
                "REVIEW" if any(c["status"] == "WARN" for c in checks) else "READY")}


def reel(data):
    text = _text(data.get("text"))
    wpm = _number(data.get("wpm", 165), "Темп речи", 30, 400)
    target = _number(data.get("target", 30), "Целевая длительность", 1, 3600)
    rows, clock = [], 0.0
    notes = ["Хронометраж приблизительный: проверьте длительность при записи"]
    for line in text.splitlines():
        if not line.strip():
            continue
        n = len(_WORD.findall(line))
        if not n:
            continue
        if len(rows) >= BEAT_MAX:
            raise ValueError("В одной проверке допустимо до 200 эпизодов сценария")
        duration = n * 60 / wpm
        flags = []
        if not rows and duration > 3:
            flags.append("Вступление длиннее 3 секунд")
        if duration > 4:
            flags.append("Эпизод длиннее 4 секунд: проверьте смену кадра")
        rows.append({"n": len(rows) + 1, "text": line, "words": n,
                     "start": round(clock, 2), "dur": round(duration, 2), "flags": flags})
        clock += duration
    if not rows:
        raise ValueError("Добавьте слова в сценарий")
    if clock > target:
        notes.append(f"Сценарий длиннее цели примерно на {clock - target:.1f} секунд")
    return {"total_words": sum(r["words"] for r in rows), "total_seconds": round(clock, 2),
            "wpm": wpm, "target": target, "beats": rows, "notes": notes}


def metrics(data):
    rows = data.get("rows")
    if not isinstance(rows, list) or not 1 <= len(rows) <= ROW_MAX:
        raise ValueError(f"Нужно от 1 до {ROW_MAX} строк статистики")
    result = []
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ValueError("Каждая строка статистики должна быть объектом")  # noqa: TRY004 — ошибка входного JSON
        account = _text(row.get("account", ""), "Аккаунт", 100, optional=True)
        values = {}
        labels = {"views": "Просмотры", "median": "Медиана просмотров",
                  "reach": "Охват", "shares": "Репосты", "follows": "Новые подписки"}
        for name, label in labels.items():
            value = row.get(name)
            values[name] = None if value is None else _number(value, label)
        if values["views"] is None:
            raise ValueError("Укажите просмотры в каждой строке")
        missing = []

        def ratio(numerator, denominator, values=values, missing=missing):
            if values[numerator] is None or not values[denominator]:
                missing.append(f"{numerator}/{denominator}")
                return None
            value = values[numerator] / values[denominator]
            if not math.isfinite(value):
                raise ValueError("Показатели слишком велики для расчёта отношения")
            return round(value, 6)

        result.append({"index": i, "account": account, **values,
                       "outlier": ratio("views", "median"), "baseline_kind": "own_median",
                       "shares_per_reach": ratio("shares", "reach"),
                       "follows_per_reach": ratio("follows", "reach"), "missing": missing})
    ranked = sorted(result, key=lambda r: (r["outlier"] is None, -(r["outlier"] or 0)))
    return {"rows": result, "ranked": ranked,
            "notes": ["Сравниваются просмотры с собственной медианой аккаунта; число подписчиков не заменяет медиану",
                      "Нет знаменателя или он равен нулю: показатель не рассчитан. Связь показателей не доказывает причину"]}


def profiles(data):
    username = _text(data.get("username"), "Ник", 65).strip()
    username = username.removeprefix("@")
    if not _USERNAME.fullmatch(username):
        raise ValueError("Укажите один ник латиницей, без ссылки, почты и пробелов")
    selected = data.get("platforms", list(PLATFORMS))
    if not isinstance(selected, list) or not 1 <= len(selected) <= len(PLATFORMS):
        raise ValueError("Выберите от 1 до 12 площадок")
    if any(not isinstance(p, str) or p not in PLATFORMS for p in selected):
        raise ValueError("Неизвестная площадка")
    result = [{"platform": p, "label": PLATFORMS[p][0], "url": PLATFORMS[p][1].format(username),
               "existence": "unverified", "identity": "unverified"} for p in dict.fromkeys(selected)]
    return {"username": username, "profiles": result,
            "note": "Это ссылки-кандидаты: существование профилей и их владелец не проверены. Одинаковый ник не подтверждает одного человека"}


def run_tool(data):
    if not isinstance(data, dict):
        raise ValueError("Ожидается объект с параметрами")  # noqa: TRY004 — ошибка входного JSON
    action = data.get("action")
    actions = {"caption": caption, "reel": reel, "metrics": metrics, "profiles": profiles, "reply": reply}
    if not isinstance(action, str) or action not in actions:
        raise ValueError("Выберите инструмент: подпись, сценарий, статистика, ссылки или ответ")
    return {"action": action, "result": actions[action](data)}


def reply(data):
    text = _text(data.get("text"), "Входящее сообщение", 5000)
    intent = data.get("intent")
    drafts = {
        "lead": ("высокий", "Что именно вас интересует и какие детали важно учесть?"),
        "support": ("высокий", "Уточните, пожалуйста, что произошло и на каком шаге возникла проблема?"),
        "question": ("средний", "Уточните, пожалуйста, какой результат вам нужен и что уже известно?"),
        "substance": ("средний", "Спасибо за мысль. Можете привести пример из вашего опыта?"),
        "noise": ("низкий", ""),
    }
    heuristic = intent is None
    if heuristic:
        low = text.casefold()
        if re.search(r"не\s*работает|ошибк|вернуть", low):
            intent = "support"
        elif re.search(r"\bцен[ауые]?\b|сколько\s+стоит|стоимост|купить|заказ", low):
            intent = "lead"
        elif "?" in text:
            intent = "question"
        elif not _WORD.search(text):
            intent = "noise"
        else:
            intent = "substance"
    if not isinstance(intent, str) or intent not in drafts:
        raise ValueError("Неизвестный тип сообщения")
    priority, draft = drafts[intent]
    steps = (["Решите, нужен ли ответ"] if intent == "noise" else
             ["Проверьте контекст переписки", "Уточните детали и отредактируйте черновик", "Отправьте ответ вручную"])
    return {"intent": intent, "heuristic": heuristic, "priority": priority,
            "suggested_reply": draft,
            "note": "Редакторская подсказка, проверьте контекст перед отправкой",
            "next_steps": steps}
