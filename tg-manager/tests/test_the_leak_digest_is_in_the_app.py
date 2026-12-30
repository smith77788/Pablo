"""Сводка «чужие контакты в ответах» видна в мини-аппе и не врёт о себе.

НАХОДКА. Изобретение №32 («сторож от увода клиентов») складывало находки в
журнал, но показывало их ТОЛЬКО командой бота `/leaks`. Владелец, который
ведёт продажи в мини-аппе, не видел сводку вовсе — а именно он решает, что с
ней делать.

Что стережётся здесь:
  * сторож ничего не блокирует, и экран говорит это прямо: «повод спросить
    человека, а не доказательство увода»;
  * ручка только читает — ни предупреждений, ни записей в журнал она не
    добавляет (иначе открытие экрана плодило бы «находки»);
  * клиент в сводке — хвост номера, а не вся переписка и не весь номер;
  * пустая сводка не рисует раздел: шум владельцу не нужен.

Замыслы 3, 6 и 8 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "services" / "mini_app_sales_home.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "screens" / "sales_manager.js").read_text("utf-8")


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


def _api_block() -> str:
    return API.split("async def leaks(request)")[1].split("\n    app.router")[0]


def test_ручка_есть_и_подключена() -> None:
    assert '"/api/miniapp/sales/leaks"' in API
    assert "api('/api/miniapp/sales/leaks')" in JS


def test_сводку_считает_сторож_а_не_ручка() -> None:
    body = _api_block()
    assert "_lg.digest(pool, uid)" in body
    assert "activity_log" not in body, "второго чтения журнала быть не должно"


def test_ручка_ничего_не_пишет_и_никого_не_предупреждает() -> None:
    body = _api_block()
    for forbidden in ("INSERT", "UPDATE", "DELETE", "notice_once", "send_message"):
        assert forbidden not in body


def test_клиент_показан_хвостом_номера() -> None:
    body = _api_block()
    assert '[-6:]' in body


def test_экран_говорит_что_это_повод_спросить() -> None:
    body = _api_block()
    assert "повод спросить человека, а не доказательство увода" in body
    assert "Ничего не блокировалось" in body
    js = _js_fn("function spLeaksHtml(")
    assert "data.note" in js


def test_пустая_сводка_не_рисует_раздел() -> None:
    js = _js_fn("function spLeaksHtml(")
    assert "if (!rows.length) return ''" in js
    assert "data === null" in js


def test_сбой_сводки_не_прячет_состав_команды() -> None:
    assert "api('/api/miniapp/sales/leaks').catch(() => null)" in JS


def test_окно_названо_числом_а_не_словами() -> None:
    body = _api_block()
    assert '"days": int(_lg.DAYS)' in body
    js = _js_fn("function spLeaksHtml(")
    assert "data.days" in js


def test_находки_и_настойчивость_берутся_из_сторожа() -> None:
    from services import leak_guard as lg

    found = lg.findings("наберите меня напрямую +380671234567")
    assert found, "телефон в ответе обязан находиться"
    assert lg.pushy("пишите мне напрямую в личку")
    body = _api_block()
    assert '"pushy": bool(r.get("pushy"))' in body


def test_свои_контакты_в_сводку_не_идут() -> None:
    from services import leak_guard as lg

    known = {lg.digits_of("+380671234567")}
    assert lg.findings("звоните +380671234567", known) == []
