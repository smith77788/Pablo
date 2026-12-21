"""«Мои кнопки» на экранах модулей — часть «🧩 Конструктора».

Владелец просил настраивать каждый модуль под себя: на экране не хватает
кнопки перехода в соседний модуль или быстрого действия. Здесь — каталог того,
что можно поставить на экран, и проверка набора кнопок. Три вида кнопок:

  * tile   — переход в любой модуль: подпись плитки из services/task_sections.py;
  * action — быстрое действие (новая сделка, добавить бота…), ключ из QUICK_ACTIONS;
  * flow   — запуск своей цепочки конструктора (её номер).

Подписи — на сервере, по-русски. Мини-апп (screens/module_panel.js) только
рисует. ИИ не участвует.
"""
from __future__ import annotations

import re

from services.task_sections import SECTIONS

MAX_BUTTONS = 8
_SCREEN_RE = re.compile(r"^s-[a-z0-9-]{1,40}$")

# Быстрые действия: ключ → подпись. Что делает ключ — карта в
# mini_app/screens/module_panel.js (_mpRun); тест сверяет обе стороны.
QUICK_ACTIONS: dict[str, str] = {
    "new_deal": "💼 Новая сделка",
    "new_contact": "👤 Новый контакт в CRM",
    "inbox": "📥 Кто ждёт ответа",
    "add_bot": "🤖 Добавить бота",
    "add_account": "📱 Добавить аккаунт",
    "new_operation": "⚙️ Новая операция",
    "mass_publish": "📤 Публикация или рассылка",
    "new_flow": "🧩 Новая цепочка",
}


def tiles() -> list[dict]:
    """Все переходы: подпись плитки и раздел. ЧИСТАЯ."""
    return [{"key": t, "section": f"{s.emoji} {s.title}"}
            for s in SECTIONS for t in s.tiles]


def valid_screen(screen: str) -> bool:
    return bool(_SCREEN_RE.match(str(screen or "")))


def clean_buttons(raw, flow_ids: set[int]) -> list[dict]:
    """Набор кнопок экрана. ValueError по-русски. ЧИСТАЯ."""
    if not isinstance(raw, list):
        raise ValueError("Кнопки переданы не списком")
    if len(raw) > MAX_BUTTONS:
        raise ValueError(f"На экране не больше {MAX_BUTTONS} своих кнопок")
    tile_keys = {t["key"] for t in tiles()}
    out: list[dict] = []
    seen = set()
    for b in raw:
        if not isinstance(b, dict):
            raise ValueError("Кнопка повреждена")
        kind = str(b.get("kind") or "")
        key = b.get("key")
        if kind == "tile":
            key = str(key or "")
            if key not in tile_keys:
                raise ValueError("Такого модуля нет")
        elif kind == "action":
            key = str(key or "")
            if key not in QUICK_ACTIONS:
                raise ValueError("Такого быстрого действия нет")
        elif kind == "flow":
            try:
                key = int(key)
            except (TypeError, ValueError):
                raise ValueError("Цепочка не найдена") from None
            if key not in flow_ids:
                raise ValueError("Цепочка не найдена среди ваших")
        else:
            raise ValueError("Неизвестный вид кнопки")
        if (kind, key) in seen:
            continue
        seen.add((kind, key))
        out.append({"kind": kind, "key": key})
    return out
