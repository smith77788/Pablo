"""Журнал Контролёра качества наконец кто-то читает.

НАХОДКА. Таблицу `bot_sales_qc_findings` не читал НИКТО: Контролёр
складывал туда разбор каждого диалога, слал одно утреннее сообщение — и на
этом история заканчивалась. Открыл мини-апп днём или на другой неделе — и
узнать, что именно теряло продажи, негде.

Что стережётся здесь:
  * разбор НЕ повторяется: читаются уже записанные выводы, модель не
    зовётся;
  * «ждёт одобрения» не выдаётся за «исправлено»: судьба исправления берётся
    у Куратора;
  * строки «ok» в журнал владельцу не идут — это шум;
  * ручка только читает.

Замыслы 3, 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "services" / "mini_app_sales_home.py").read_text("utf-8")
QC = (ROOT / "services" / "sales_qc.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "screens" / "sales_manager.js").read_text("utf-8")


def _api_block() -> str:
    return API.split("async def quality(request)")[1].split("\n    app.router")[0]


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


def test_ручка_есть_и_дверь_на_экране() -> None:
    assert '"/api/miniapp/sales/quality"' in API
    assert 'onclick="spQuality()"' in JS
    assert "api('/api/miniapp/sales/quality')" in JS


def test_журнал_читается_а_не_пересчитывается() -> None:
    body = _api_block()
    assert "_qc.recent(pool, uid)" in body
    for forbidden in ("ai_gateway", "review(", "INSERT", "UPDATE", "DELETE"):
        assert forbidden not in body


def test_чтение_ограничено_владельцем_и_окном() -> None:
    block = QC.split("async def recent(")[1].split("\ndef fix_label")[0]
    assert "f.owner_id=$1" in block
    assert "make_interval(days => $2)" in block
    assert "LIMIT $3" in block


def test_строки_ok_владельцу_не_показываются() -> None:
    block = QC.split("async def recent(")[1].split("\ndef fix_label")[0]
    assert "f.kind <> 'ok'" in block


def test_ждёт_одобрения_не_выдаётся_за_исправлено() -> None:
    from services import sales_qc as qc

    assert qc.fix_label("proposed") == "исправление ждёт вашего одобрения"
    assert qc.fix_label("approved") == "исправление в базе знаний"
    assert qc.fix_label("rejected") == "исправление вы отклонили"
    assert qc.fix_label("") == ""
    assert qc.fix_label("нечто") == ""


def test_подписи_видов_те_же_что_у_бота() -> None:
    from services import sales_qc as qc

    assert set(qc.KINDS) == {"lost", "wrong", "unhappy"}
    body = _api_block()
    assert "_qc.KIND_LABEL[k]" in body
    assert "KIND_LABEL" not in JS, "экран не должен держать свой список видов"


def test_пустой_журнал_объясняет_себя() -> None:
    js = _js_fn("function spQualityHtml(")
    assert "проблем не нашёл" in js
    assert "раз в сутки" in js


def test_клиент_показан_хвостом_номера() -> None:
    body = _api_block()
    assert "[-6:]" in body
