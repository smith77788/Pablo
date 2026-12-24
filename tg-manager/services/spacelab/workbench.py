"""Личные страницы из зарегистрированных модулей Infragram.

Модуль можно поставить, только если он уже есть в каталоге: страница хранит
ссылку, а не код и не права. Открывает его тот же обработчик, что и плитку в
«Разделах», поэтому доступ не расширяется.
"""
from __future__ import annotations

import re
from typing import Any

from services import screen_panels as sp
from services.spacelab import model as md


# Слова, которыми владелец зовёт модуль, если они не совпадают с его названием.
ALIASES = {
    "клиент": "CRM", "сделк": "CRM", "задач": "Операции", "очеред": "Операции", "статистик": "Дашборд",
    "итог": "Дашборд", "отчёт": "Дашборд", "сообщени": "Входящие", "публикац": "Рассылки", "рассылк": "Рассылки",
    "пост": "Рассылки", "групп": "Каналы", "чат": "Каналы", "прокси": "Прокси", "продаж": "Менеджер продаж",
    "цепочк": "Конструктор", "автоматизац": "Конструктор", "сообществ": "Конструктор сообществ",
}


def modules() -> list[dict[str, str]]:
    out = [{"ref": "tile:" + t["key"], "label": t["key"], "group": t["section"]} for t in sp.tiles()]
    return out + [{"ref": "action:" + k, "label": v, "group": "⚡ Быстрые действия"} for k, v in sp.QUICK_ACTIONS.items()]


def refs() -> set[str]:
    return {m["ref"] for m in modules()}


def compile_text(text: str) -> dict[str, Any]:
    """«Страница Продажи: CRM, Входящие» — по строке или предложению на страницу.

    Непонятое возвращается списком, а не пропадает."""
    space = md.blank("workbench", "Моё рабочее место")
    names = {re.sub(r"[^\w]+", " ", m["label"].lower()).strip(): m for m in modules()}
    unclear: list[str] = []
    rows = [r for r in re.split(r"\n|(?<=[^\W\d_])\.\s+(?=[^.\n]{1,60}:)", text or "") if r.strip(" .")] or ["Главная"]
    for n, row in enumerate(rows[:20], 1):
        title, _, rest = row.partition(":")
        title = re.sub(r"^\s*страниц\w*\s+", "", title, flags=re.I).strip()[:60] or f"Страница {n}"
        pid = f"g:page_{n}"
        space["nodes"][pid] = md.make_node("page", key=f"page_{n}", pos=float(n), title=title[0].upper() + title[1:],
                                           why={"src": "intent", "text": f"«{row.strip()[:160]}»"})
        for k, word in enumerate([w.strip() for w in re.split(r"[,;]|\sи\s", rest.rstrip(" .")) if w.strip()][:40], 1):
            q = re.sub(r"[^\w]+", " ", word.lower()).strip()
            hit = names.get(q) or next((m for name, m in names.items() if q and (name.startswith(q) or q in name.split())), None)
            hit = hit or next((names.get(title.lower()) for stem, title in ALIASES.items() if q.startswith(stem)), None)
            if not hit:
                unclear.append(word[:80])
                continue
            space["nodes"][f"t:{n}_{k}"] = md.make_node("tile", key=f"t{n}_{k}", parent=pid, pos=float(k), ref=hit["ref"],
                                                       label=hit["label"], why={"src": "intent", "text": f"«{word[:80]}»"})
    return {"space": md.validate(space), "unclear": unclear, "conflicts": [], "assumed": []}
