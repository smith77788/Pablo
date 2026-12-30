"""Напомнить об оплате можно прямо из переписки.

Счёт покупателя в переписке уже видно, но тап по нему вёл только в список
заказов: напомнить — значит найти там этот заказ глазами среди остальных.
Напоминание уходит живому человеку, поэтому дверь берётся УЖЕ
СУЩЕСТВУЮЩАЯ, со своими предохранителями, а не заводится вторая.
"""
from __future__ import annotations

import ast
from pathlib import Path
from unittest.mock import patch

from services import customer_orders as co
from tests import miniapp_source
from tests.miniapp_source import api_routes, js_function, py_function


def _row(**kw):
    base = {"currency": "RUB", "invoice_currency": None, "paid_n": 0,
            "paid_cents": 0, "last_paid_at": None, "waiting_n": 0,
            "waiting_cents": 0, "oldest_invoice_at": None,
            "waiting_first_id": None}
    base.update(kw)
    return base


def test_напоминают_про_самый_старый_счёт():
    import datetime as dt
    old = dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc)
    new = dt.datetime(2026, 5, 1, tzinfo=dt.timezone.utc)
    d = co.summary([
        _row(currency="USD", waiting_n=1, waiting_cents=5000,
             oldest_invoice_at=new, waiting_first_id=22),
        _row(currency="RUB", waiting_n=1, waiting_cents=100000,
             oldest_invoice_at=old, waiting_first_id=11),
    ])
    assert d["waiting_order_id"] == 11, "напомнить надо про самый забытый счёт"


def test_без_неоплаченного_счёта_номера_заказа_нет():
    d = co.summary([_row(paid_n=1, paid_cents=100000)])
    assert d["waiting_order_id"] is None


def test_кнопка_появляется_только_при_неоплаченном_счёте():
    body = js_function("_ibOrdersLine")
    assert "Number(o.waiting_order_id || 0)" in body
    assert "inboxRemindPayment(" in body


def test_отправка_идёт_уже_существующей_дверью():
    body = js_function("inboxRemindPayment")
    assert "'/api/miniapp/sales/order/' + id + '/payment_reminder'" in body
    assert "method: 'POST'" in body


def test_перед_отправкой_спрашивают():
    body = js_function("inboxRemindPayment")
    assert "askConfirm(" in body
    # Подтверждение обязано стоять ДО похода на сервер.
    assert body.index("askConfirm(") < body.index("api(")


def test_отказ_сервера_возвращает_кнопку_и_говорит_словами():
    body = js_function("inboxRemindPayment")
    assert "errRu(e)" in body, "причину отказа читает человек, а не консоль"
    assert "btn.disabled = false" in body, "после отказа тап должен быть возможен"


def _assert_no_client_side_guard(body):
    # Сутки молчания, проверку оплаты и принадлежность заказа держит сервер.
    for forbidden in ("notify_dedup", "localStorage", "Date.now()"):
        assert forbidden not in body, forbidden


def test_экран_не_заводит_своих_предохранителей():
    _assert_no_client_side_guard(js_function("inboxRemindPayment"))


def test_запрет_проверяет_всю_функцию_и_не_соседнюю():
    # A forbidden client guard after the old 1200-character boundary must fail,
    # while the same token in a neighboring function is outside this invariant.
    start = "async function inboxRemindPayment(oid) {\n/* } " + "x" * 1300 + "*/\nconst quoted = \"}\";\n"
    for forbidden in ("notify_dedup", "localStorage", "Date.now()"):
        end = "\n}\nfunction neighbor() { " + forbidden + "; }"

        def extract(body):
            with patch.object(miniapp_source, "miniapp_html", return_value=start + body + end), \
                    patch.object(miniapp_source, "screen_files", return_value=()):
                return miniapp_source.js_functions.__wrapped__()["inboxRemindPayment"]

        _assert_no_client_side_guard(extract("return;"))
        try:
            _assert_no_client_side_guard(extract(forbidden + ";"))
        except AssertionError as exc:
            assert str(exc).splitlines()[0] == forbidden
        else:
            raise AssertionError(f"guard missed {forbidden} after the old window")


_PAYMENT_PATH = "/api/miniapp/sales/order/{oid}/payment_reminder"
_PAYMENT_HANDLER = "sp_order_payment_reminder"


def _assert_payment_route_binding(source):
    setup = [node for node in ast.parse(source).body
             if isinstance(node, ast.FunctionDef) and node.name == "setup_routes"]
    assert len(setup) == 1, "expected one local Sales route setup"
    bindings = []
    # The actual registration is a direct call inside the local setup function,
    # not a string/comment or a route matching somewhere else in the API tree.
    for statement in setup[0].body:
        call = statement.value if isinstance(statement, ast.Expr) else None
        if not isinstance(call, ast.Call) or len(call.args) < 2:
            continue
        method = call.func
        if not (isinstance(method, ast.Attribute) and method.attr.startswith("add_")
                and isinstance(method.value, ast.Attribute) and method.value.attr == "router"
                and isinstance(method.value.value, ast.Name) and method.value.value.id == "app"):
            continue
        path = call.args[0].value if isinstance(call.args[0], ast.Constant) else None
        handler = call.args[1].id if isinstance(call.args[1], ast.Name) else None
        if path == _PAYMENT_PATH or handler == _PAYMENT_HANDLER:
            bindings.append((method.attr, path, handler))
    assert bindings == [("add_post", _PAYMENT_PATH, _PAYMENT_HANDLER)], bindings


def test_дверь_с_предохранителями_на_месте():
    assert _PAYMENT_PATH in api_routes()
    sales = Path(__file__).resolve().parents[1] / "services" / "mini_app_sales.py"
    _assert_payment_route_binding(sales.read_text("utf-8"))
    body = py_function("services/mini_app_sales.py", _PAYMENT_HANDLER)
    assert "notify_dedup_ok" in body and "Заказ не найден" in body


def test_подмена_пути_метода_или_обработчика_не_проходит():
    correct = f'def setup_routes(app):\n    app.router.add_post("{_PAYMENT_PATH}", {_PAYMENT_HANDLER})\n'
    _assert_payment_route_binding(correct)
    mutations = (
        correct.replace(_PAYMENT_PATH, "/wrong/path"),
        correct.replace("add_post", "add_get"),
        correct.replace(_PAYMENT_HANDLER, "wrong_handler"),
        correct + f'    app.router.add_post("{_PAYMENT_PATH}", wrong_handler)\n',
        f'def setup_routes(app):\n    description = "{_PAYMENT_PATH}"\n',
    )
    for mutated in mutations:
        try:
            _assert_payment_route_binding(mutated)
        except AssertionError:
            pass
        else:
            raise AssertionError("invalid registration passed the route binding guard")
