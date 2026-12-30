"""Владелец видит, куда ушло обращение, и не слышит обещания блокировки.

НАХОДКА. Быстрая жалоба складывала в `strike_reports` подробности отправки —
каждый адрес, успех и ошибку отправителя, — и эту таблицу не читал НИКТО. На
экране жалоб стояло только «Форма abuse: отправлена/нет», а узнать, ушли ли
письма и почему не ушли («Email не настроены»), было негде.

Что стережётся здесь (правила Trust & Safety этого продукта):
  * отправлено — это НЕ «принято» и не решение модерации, и экран говорит
    это прямо; блокировку мы не обещаем;
  * ошибка показывается словами отправителя, а не нашим выводом;
  * нет записи — так и сказано, а не ноль писем;
  * ручка только читает и ничего никуда не отправляет;
  * цель берётся из запроса, но строки — только владельца.

Замыслы 3, 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "services" / "mini_app_protection.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "screens" / "app_complaints_audience.js").read_text("utf-8")


def _api_block() -> str:
    return API.split("async def strike_letters(request")[1].split(
        "\n    async def")[0]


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


def test_ручка_есть_и_разбор_жалобы_её_зовёт() -> None:
    assert '"/api/miniapp/strike/letters"' in API
    assert "api('/api/miniapp/strike/letters?target='" in JS
    assert "strikeLoadLetters(op.target, bg)" in JS


def test_строки_только_владельца() -> None:
    body = _api_block()
    assert "WHERE owner_id=$1 AND target=$2" in body


def test_ручка_ничего_не_отправляет() -> None:
    body = _api_block()
    for forbidden in ("INSERT", "UPDATE", "DELETE", "_send_email",
                      "submit_abuse_form", "execute_mini_strike"):
        assert forbidden not in body


def test_блокировка_не_обещается() -> None:
    body = _api_block()
    assert "не «принято» и не решение модерации" in body
    assert "заблокир" not in body.lower()
    js = _js_fn("async function strikeLoadLetters(")
    assert "d.note" in js
    assert "заблокир" not in js.lower()


def test_ошибка_это_слова_отправителя() -> None:
    body = _api_block()
    assert '"error": str(item.get("err") or "")[:200]' in body
    js = _js_fn("async function strikeLoadLetters(")
    assert "l.error" in js


def test_нет_записи_это_не_ноль_писем() -> None:
    body = _api_block()
    assert '"found": False' in body
    assert "не сохранилось" in body
    js = _js_fn("async function strikeLoadLetters(")
    assert "if (!d.found)" in js


def test_цель_без_собачки_и_с_пределом_длины() -> None:
    body = _api_block()
    assert 'lstrip("@")[:120]' in body
    assert "Не указана цель" in body


def test_окно_закрыли_пока_читали_ответ_не_рисуется() -> None:
    js = _js_fn("async function strikeLoadLetters(")
    assert "bg.isConnected" in js
