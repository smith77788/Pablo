"""Заглушённую подсказку можно вернуть — по одной, из мини-аппа.

НАХОДКА, названная самим кодом. В `bot/handlers/organism_nudge.py` написано
прямо: «в мини-аппе экрана восстановления нет». Вернуть уведомления можно
было только командой бота `/unmute` и только ВСЕ разом, так что «больше не
напоминать» оставалось ловушкой: важный сигнал возвращался лишь вместе с
теми подсказками, которые владелец заглушил осознанно.

Что стережётся здесь:
  * список молчащих собирается из ТОГО ЖЕ построителя подсказок — второй
    таблицы заголовков нет;
  * у подсказки, чьё условие сейчас не выполняется, названия и быть не
    может: отдаём id и говорим это словами, а не выдумываем текст;
  * возврат одной подсказки не трогает остальные;
  * «вернул» без единого возврата не пишется (409);
  * «вернуть все» спрашивает подтверждение.

Замыслы 3, 6 и 8 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "services" / "mini_app_parser.py").read_text("utf-8")
BRAIN = (ROOT / "services" / "organism" / "brain.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "screens" / "app_shell.js").read_text("utf-8")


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


def test_маршруты_есть_и_подключены() -> None:
    assert '"/api/miniapp/organism/silenced"' in API
    assert '"/api/miniapp/organism/unmute"' in API
    assert "api('/api/miniapp/organism/silenced')" in JS
    assert "api('/api/miniapp/organism/unmute'" in JS


def test_названия_берутся_у_построителя_подсказок() -> None:
    block = BRAIN.split("def silenced(")[1].split("\nasync def unmute")[0]
    assert "build_suggestions(snap, (), {}, now)" in block
    assert "title" in block


def test_подсказка_без_условия_названа_честно() -> None:
    body = API.split("async def organism_silenced(request")[1].split(
        "\n    async def")[0]
    assert "Условие этой подсказки сейчас не выполняется." in body
    js = _js_fn("async function loadSilencedHints(")
    assert "i.title || i.id" in js


def test_возврат_одной_не_трогает_остальные() -> None:
    block = BRAIN.split("async def unmute(")[1].split("\nSNOOZE_KEY")[0]
    assert "fresh.pop(sid, None)" in block
    assert "if str(x) != sid" in block


def test_ничего_не_вернулось_это_не_готово() -> None:
    body = API.split("async def organism_unmute(request")[1].split(
        "\n    async def")[0]
    assert "if not back:" in body and "409" in body
    assert "Возвращать нечего" in body


def test_вернуть_все_спрашивает_подтверждение() -> None:
    js = _js_fn("async function unmuteHint(")
    assert "askConfirm(" in js
    assert "снова начнут приходить" in js


def test_пустой_список_не_рисует_раздел() -> None:
    js = _js_fn("async function loadSilencedHints(")
    assert "if (!items.length)" in js


def test_список_молчащих_различает_срок_и_навсегда() -> None:
    from services.organism import brain

    now = 1_000.0
    rows = brain.silenced({}, ["forever_one"], {"timed_one": now + 60}, now)
    kinds = {r["id"]: r["how"] for r in rows}
    assert kinds == {"timed_one": "snoozed", "forever_one": "dismissed"}


def test_истёкшая_глушилка_в_список_не_попадает() -> None:
    from services.organism import brain

    now = 1_000.0
    rows = brain.silenced({}, [], {"old_one": now - 5}, now)
    assert rows == []


def test_срок_пишет_сервер_а_не_экран() -> None:
    body = API.split("async def organism_silenced(request")[1].split(
        "\n    async def")[0]
    assert "owner_zone(pool, uid)" in body and "until_text" in body
    js = _js_fn("async function loadSilencedHints(")
    assert "i.until_text" in js
    assert "new Date(" not in js
