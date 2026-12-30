"""Предупреждения ИИ-аналитика можно приглушить из мини-аппа.

Разбор инфраструктуры в мини-аппе есть, а управлять его уведомлениями было
нечем: кнопки «😴 1ч / 6ч / 24ч» и «🔄 Снять снуз» жили только под
сообщением бота (замыслы 3 и 8 docs/INTENT.md).

Главный дефект под этим: `snooze_alerts` пишет ТОЛЬКО в память процесса, а
про platform_settings помнил обработчик бота у себя. Два места помнят об
одном — и третий интерфейс легко забыл бы про базу, тогда снуз жил бы до
первого перезапуска, а владелец считал бы, что выключил надолго.
"""
from __future__ import annotations

from pathlib import Path

from tests.miniapp_source import api_routes

ROOT = Path(__file__).resolve().parents[1]
IC = (ROOT / "services" / "infra_copilot.py").read_text("utf-8")
SRC = (ROOT / "services" / "mini_app_infra.py").read_text("utf-8")
BOT = (ROOT / "bot" / "handlers" / "infra_analytics.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "screens" / "infra.js").read_text("utf-8")


def _fn(src: str, name: str) -> str:
    i = src.index(name)
    start = src.index("\n", i) + 1
    indent = len(src[:i].rsplit("\n", 1)[-1])
    out = []
    for line in src[start:].splitlines():
        if line.strip() and len(line) - len(line.lstrip()) <= indent:
            break
        out.append(line)
    return "\n".join(out)


def _js_fn(name: str) -> str:
    i = JS.index(name)
    start = JS.index("{", i)
    depth = 0
    for j in range(start, len(JS)):
        if JS[j] == "{":
            depth += 1
        elif JS[j] == "}":
            depth -= 1
            if depth == 0:
                return JS[i:j + 1]
    raise AssertionError(f"не нашёл конец функции {name}")


def test_маршруты_снуза_зарегистрированы() -> None:
    assert "/api/miniapp/infra/copilot/snooze" in api_routes()


def test_у_подсистемы_есть_общий_снуз_и_его_снятие() -> None:
    assert "async def snooze(" in IC
    assert "async def unsnooze(" in IC


def test_общий_снуз_пишет_и_память_и_базу() -> None:
    body = _fn(IC, "async def snooze(")
    assert "snooze_alerts(int(owner_id), h)" in body
    assert "set_platform_setting(" in body
    assert "copilot_snooze_" in body


def test_снятие_снуза_тоже_доходит_до_базы() -> None:
    body = _fn(IC, "async def unsnooze(")
    assert "_snooze_until.pop(int(owner_id), None)" in body
    assert 'str(0) if False else "0"' in body or '"0"' in body


def test_бот_больше_не_помнит_про_базу_сам() -> None:
    """У бота и мини-аппа одна дорога: иначе они разойдутся."""
    assert "await _cop.snooze(pool, callback.from_user.id, float(hours))" in BOT
    assert "await _cop.unsnooze(pool, callback.from_user.id)" in BOT
    assert "copilot_snooze_{callback.from_user.id}" not in BOT


def test_мини_апп_зовёт_общий_код() -> None:
    body = _fn(SRC, "async def copilot_snooze_set(")
    assert "_ic.snooze(pool, uid, hours)" in body
    assert "_ic.unsnooze(pool, uid)" in body


def test_слишком_долгий_снуз_отклоняется() -> None:
    body = _fn(SRC, "async def copilot_snooze_set(")
    assert "_ic.MAX_SNOOZE_HOURS" in body
    assert "400" in body
    assert "MAX_SNOOZE_HOURS = 72" in IC


def test_нечисловые_часы_отклоняются() -> None:
    body = _fn(SRC, "async def copilot_snooze_set(")
    assert "Неверное число часов" in body


def test_состояние_подтверждается_а_не_обещается() -> None:
    body = _fn(SRC, "async def copilot_snooze_set(")
    assert "_ic.is_snoozed(uid)" in body
    assert "Состояние уведомлений не подтвердилось" in body
    assert "503" in body


def test_без_владельца_ручки_молчат() -> None:
    assert "Unauthorized" in _fn(SRC, "async def copilot_snooze_get(")
    assert "Unauthorized" in _fn(SRC, "async def copilot_snooze_set(")


def test_экран_инфры_показывает_и_меняет_состояние() -> None:
    assert "window['icoSnoozeLoad']" in JS
    load = _js_fn("async function icoSnoozeLoad(")
    assert "/api/miniapp/infra/copilot/snooze" in load
    render = _js_fn("function icoSnoozeRender(")
    assert "Присылать снова" in render
    assert "молчат ещё" in render


def test_кнопка_возврата_уведомлений_шлёт_ноль_часов() -> None:
    render = _js_fn("function icoSnoozeRender(")
    assert "icoSnoozeSet(0)" in render
    setter = _js_fn("async function icoSnoozeSet(")
    assert "hours: Number(hours)" in setter
