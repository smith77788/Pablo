"""Лучшие ответы дошли до мини-аппа, и отказ назван причиной.

НАХОДКА. Изобретение №26 («ответ, который учится у лучшего оператора»:
пары «вопрос → ответ», после которых клиент купил) работало только в скрытой
команде бота `/best`. Владелец, который ведёт продажи в приложении, этих пар
не видел и не мог перенести ни одну в образцы ИИ-менеджера — знание лучшего
оператора оставалось в переписке.

ВТОРАЯ НАХОДКА. `promote` отказывал одним `False` сразу по четырём разным
причинам (нет продавца, чужой продавец, пара слишком короткая, вопрос уже в
образцах). Экран мог сказать только «не получилось», хотя «уже в образцах» и
«слишком короткая пара» требуют от владельца разных действий.

Замыслы 3 и 8 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "services" / "mini_app_best_answers.py").read_text("utf-8")
BA = (ROOT / "services" / "best_answers.py").read_text("utf-8")
WIRE = (ROOT / "services" / "mini_app_sales.py").read_text("utf-8")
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


def test_ручки_появились_и_подключены() -> None:
    assert '"/api/miniapp/best_answers"' in API
    assert '"/api/miniapp/best_answers/{dialog_id}/promote"' in API
    assert "mini_app_best_answers.setup_routes(app, pool)" in WIRE


def test_экран_продаж_их_зовёт() -> None:
    assert "api('/api/miniapp/best_answers')" in JS
    assert "'/api/miniapp/best_answers/' + Number(dialogId) + '/promote'" in JS


def test_причина_отказа_называется_словами() -> None:
    assert "async def refusal(pool, owner_id: int, pair: dict) -> str:" in BA
    for reason in ("уже лежит в образцах", "Слишком короткая пара",
                   "Продавец не найден"):
        assert reason in BA


def test_запись_и_причина_проверяют_одно_и_то_же() -> None:
    """Второго набора правил быть не должно: promote зовёт refusal."""
    body = BA.split("async def promote(")[1].split("\ndef ")[0]
    assert "await refusal(pool, owner_id, pair)" in body
    assert "already_example" not in body, "правило живёт в refusal, а не в двух местах"


def test_ручка_отдаёт_причину_а_не_просто_отказ() -> None:
    body = API.split("async def best_promote")[1].split("\n    app.router")[0]
    assert "_ba.refusal(pool, uid, pair)" in body
    assert "return _err(why, 409)" in body
    assert '503' in body, "запись не удалась — это не «готово»"


def test_чужой_диалог_не_открывается() -> None:
    body = API.split("async def best_promote")[1].split("\n    app.router")[0]
    assert "_ba.pair_of(pool, uid, dialog_id)" in body
    assert '"Диалог не найден", 404' in body


def test_уже_перенесённое_помечено_сервером() -> None:
    assert "_ba.already_example(" in API
    js = _js_fn("function spBestHtml(")
    assert "p.already" in js
    assert "уже в образцах" in js


def test_кнопки_нет_там_где_перенос_отвергнут() -> None:
    js = _js_fn("function spBestHtml(")
    assert "p.already" in js.split("UI.button(")[0], (
        "у перенесённой пары кнопки быть не должно")


def test_окно_отбора_названо_числом() -> None:
    assert '"window_days": int(_ba.WINDOW_DAYS)' in API
    js = _js_fn("function spBestHtml(")
    assert "data.window_days" in js


def test_сбой_списка_не_роняет_экран_продаж() -> None:
    assert "api('/api/miniapp/best_answers').catch(() => null)" in JS
    js = _js_fn("function spBestHtml(")
    assert "data === null" in js and "не прочитался" in js


def test_пустой_список_не_рисует_пустой_раздел() -> None:
    js = _js_fn("function spBestHtml(")
    assert "if (!rows.length) return ''" in js
