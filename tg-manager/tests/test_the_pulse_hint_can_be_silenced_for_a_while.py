"""Подсказку Пульса можно заглушить на срок, а не только убить навсегда.

НАХОДКА. У подсказки в мини-аппе была ровно одна кнопка «✕», и она отклоняла
подсказку НАВСЕГДА одним тапом, без подтверждения. Заглушить на срок умел
только бот — кнопкой под сообщением, то есть это было доступно лишь тому, кто
нашёл то самое сообщение в переписке. Человек с одной незакрытой проблемой
либо получал её сутками, либо гасил навсегда — и вместе с ней переставал
верить остальным уведомлениям, включая риск бана.

Что стережётся здесь:
  * сроки и запись — те же, что у бота (`organism.brain`), второго списка
    сроков нет;
  * неизвестный срок отклоняется, а не глушит «как-нибудь»;
  * если запись не легла — 503, а не «заглушено»;
  * «навсегда» названо последствиями и не выбирается случайным тапом;
  * время окончания считает сервер в поясе владельца, а не экран.

Замыслы 3, 6 и 8 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "services" / "mini_app_parser.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "screens" / "app_shell.js").read_text("utf-8")


def _api_block() -> str:
    return API.split("async def organism_snooze(request")[1].split(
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


def test_ручка_есть_и_подключена() -> None:
    assert '"/api/miniapp/organism/snooze"' in API
    assert "api('/api/miniapp/organism/snooze'" in JS


def test_сроки_и_запись_берутся_у_бота() -> None:
    body = _api_block()
    assert "_brain.snooze(pool, uid, sid, code)" in body
    assert "_brain.snooze_seconds(code)" in body
    assert "SNOOZE_PRESETS" not in body, "второго списка сроков быть не должно"


def test_неизвестный_срок_отклоняется() -> None:
    from services.organism import brain

    assert brain.snooze_seconds("навсегда") == 0
    assert brain.snooze_seconds("24h") == 24 * 3600
    body = _api_block()
    assert "Неизвестный срок" in body and "400" in body


def test_незаписанная_заглушка_это_не_заглушено() -> None:
    body = _api_block()
    assert "if not until:" in body
    assert "503" in body and "Заглушить не вышло" in body


def test_срок_окончания_считает_сервер_в_поясе_владельца() -> None:
    body = _api_block()
    assert "owner_zone(pool, uid)" in body
    assert '"until_text"' in body
    js = _js_fn("async function dismissPulse(")
    assert "d.until_text" in js
    assert "Date.now()" not in js, "экран не должен считать срок сам"


def test_все_сроки_бота_предложены_в_мини_аппе() -> None:
    from services.organism import brain

    js = _js_fn("async function dismissPulse(")
    for code, _label, _secs in brain.SNOOZE_PRESETS:
        assert f"value:'{code}'" in js, f"срок {code} не предложен"


def test_навсегда_названо_последствиями_и_не_первое() -> None:
    js = _js_fn("async function dismissPulse(")
    assert "Больше не напоминать" in js
    assert "не вернётся" in js
    assert js.index("value:'6h'") < js.index("value:'off'")


def test_заглушка_пер_подсказка_а_не_общая() -> None:
    from services.organism import brain

    now = 1_000.0
    active = brain.active_snoozes({"a": now + 60, "b": now - 60}, now)
    assert active == {"a": now + 60}, "истёкшая глушилка не должна молчать вечно"


def test_отказ_не_выдаётся_за_успех_на_экране() -> None:
    js = _js_fn("async function dismissPulse(")
    assert "Не удалось заглушить" in js
    assert "if (!pick) return;" in js
