"""Автопилот ассистента виден и переключается в мини-аппе, а не только в боте.

Тумблер жил в bot/handlers/ai_assistant.py. Мини-апп — главный интерфейс
(docs/INTENT.md, замысел 3), и настройка, которой там нет, для владельца не
существует: он не видел, выполняет ли ассистент действия без переспроса.
"""
from __future__ import annotations

import re
from pathlib import Path

from tests.miniapp_source import api_function, api_routes, api_source

ROOT = Path(__file__).resolve().parents[1]
# Экран и сервис читаем по имени, а API-слой — через tests.miniapp_source:
# привязка к пути монолита слепнет на первом же выносе ручки в модуль.
SETTINGS = (ROOT / "mini_app" / "screens" / "app_settings.js").read_text(encoding="utf-8")
SERVICE = (ROOT / "services" / "ai_autopilot.py").read_text(encoding="utf-8")


def test_маршруты_автопилота_заведены() -> None:
    assert "/api/miniapp/ai/autopilot" in api_routes()
    assert 'app.router.add_get("/api/miniapp/ai/autopilot", ai_autopilot_get)' in api_source()
    assert 'app.router.add_post("/api/miniapp/ai/autopilot", ai_autopilot_set)' in api_source()


def test_чтение_состояния_не_фейлится_закрыто() -> None:
    """Экран не должен выдавать «выключено» за проверенный факт."""
    assert "async def state(" in SERVICE
    body = SERVICE.split("async def state(", 1)[1].split("async def set_enabled", 1)[0]
    # В `state` нет перехвата: сбой обязан дойти до вызывающего.
    assert "except Exception" not in body, "state() глушит сбой — это и есть ложь про настройку"
    getter = api_function("ai_autopilot_get")
    assert "_ap.state(" in getter, "GET читает через is_enabled — покажет False при сбое"
    assert "is_enabled(" not in getter, "GET всё ещё читает через закрытый фейл"


def test_запись_проверяет_тип_и_фактический_результат() -> None:
    setter = api_function("ai_autopilot_set")
    assert "isinstance(want, bool)" in setter, "on принимается без проверки типа"
    assert "set_enabled" in setter
    # set_enabled при сбое записи возвращает прежнее состояние — тумблер не
    # должен показать включение, которого не произошло.
    assert "bool(now_on) != want" in setter


def test_экран_монтирует_секцию_и_зовёт_её_при_открытии() -> None:
    assert "function _apilotMount()" in SETTINGS
    assert "loadAiAutopilot();" in SETTINGS
    open_fn = SETTINGS.split("async function openSettings()", 1)[1][:2600]
    assert "loadAiAutopilot()" in open_fn, "секция не загружается при открытии настроек"


def test_включение_спрашивает_подтверждение() -> None:
    fn = SETTINGS.split("async function toggleAiAutopilot(", 1)[1][:2000]
    assert "askConfirm" in fn, "включение автопилота идёт без подтверждения"
    # Выключение — безопасная сторона, подтверждение только на включении.
    assert re.search(r"if\s*\(want\s*&&\s*!await askConfirm", fn)


def test_сбой_чтения_показан_а_не_спрятан_под_выключено() -> None:
    fn = SETTINGS.split("async function loadAiAutopilot()", 1)[1][:2000]
    assert "Не удалось прочитать" in fn
    assert "Повторить" in fn, "после сбоя нет способа повторить"


def test_сбой_записи_возвращает_тумблер_к_состоянию_базы() -> None:
    fn = SETTINGS.split("async function toggleAiAutopilot(", 1)[1][:2000]
    catch = fn.split("} catch", 1)[1][:600]
    assert "loadAiAutopilot()" in catch, "после сбоя тумблер остаётся в выдуманном состоянии"


def test_подпись_не_обещает_отмену_защит() -> None:
    """Автопилот снимает подтверждение, а не гейты исполнителей — текст об этом."""
    row = SETTINGS.split("function _apilotRow(", 1)[1][:1600]
    assert "карантин" in row and "не переспрашивая" in row
