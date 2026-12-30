"""Пульт продаж ведёт по деньгам, а не по тому, кто попался первым.

НАХОДКА. Изобретение №19 («сначала самые дорогие минуты») считало порядок
только для команды бота `/queue` и часового напоминания. На пульте продаж в
мини-аппе диалоги шли как придётся, и человек брал верхний, а не тот, где
деньги горят быстрее всего.

Что стережётся здесь:
  * порядок и ВСЕ подписи приходят с сервера: соберёт их экран — и «оценка
    по среднему заказу» превратится в обещание, а на новой валюте бот и
    мини-апп скажут разное;
  * у неизвестной суммы число не печатается вовсе, и строка прямо говорит,
    что стоит в конце;
  * суммы считаются ПО ВАЛЮТАМ, общего итога нет;
  * ручка ничего не пишет и никому не отправляет;
  * сбой очереди не прячет сами диалоги пульта.

Замыслы 3, 7 и 9 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "services" / "mini_app_sales_desk.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "sales_desk.js").read_text("utf-8")


def _api_block() -> str:
    return API.split("async def desk_queue(request")[1].split("\n    app.router")[0]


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


def test_ручка_есть_и_экран_её_зовёт() -> None:
    assert '"/api/miniapp/sales/desk/queue"' in API
    assert "api('/api/miniapp/sales/desk/queue')" in JS


def test_порядок_считает_сервис_очереди() -> None:
    body = _api_block()
    assert "_mq.queue(pool, uid)" in body
    assert "sort(" not in body, "второй сортировки быть не должно"
    assert "SELECT" not in body


def test_подписи_берутся_у_сервиса_а_не_у_экрана() -> None:
    body = _api_block()
    assert "_mq.labels(r)" in body
    js = _js_fn("function queueBlock(")
    assert "r.burn" in js and "r.wait" in js and "r.source" in js
    assert "/ 100" not in js, "деньги экран не считает"


def test_неизвестная_сумма_не_печатает_число() -> None:
    from services import money_queue as mq

    lab = mq.labels({"source": "unknown", "minutes": 30, "burn_cents": 500,
                     "value_cents": 9999, "currency": "UAH"})
    assert lab["burn"] == "" and lab["value"] == ""
    assert lab["source"] == "сумма неизвестна"
    js = _js_fn("function queueBlock(")
    assert "сумма неизвестна" in js and "не придумываем" in js


def test_оценка_названа_оценкой() -> None:
    from services import money_queue as mq

    lab = mq.labels({"source": "average", "minutes": 70, "burn_cents": 1234,
                     "value_cents": 50000, "currency": "UAH"})
    assert lab["source"] == "оценка по среднему заказу"
    assert lab["wait"] == "1 ч 10 мин"
    body = _api_block()
    assert "Это оценка, а не прогноз" in body


def test_суммы_по_валютам_без_общего_итога() -> None:
    body = _api_block()
    assert "по валютам" in body and "общего итога нет" in body
    js = _js_fn("function queueBlock(")
    assert "итого" not in js.lower()


def test_ручка_ничего_не_пишет() -> None:
    body = _api_block()
    for forbidden in ("INSERT", "UPDATE", "DELETE", "send_message",
                      "mark_pinged"):
        assert forbidden not in body


def test_сбой_очереди_не_прячет_диалоги() -> None:
    assert "api('/api/miniapp/sales/desk/queue').catch(() => null)" in JS
    js = _js_fn("function queueBlock(")
    assert "if (!rows.length) return ''" in js


def test_занятый_диалог_помечен() -> None:
    body = _api_block()
    assert '"taken_by"' in body
    js = _js_fn("function queueBlock(")
    assert "r.taken_by" in js


def test_в_очередь_идёт_только_ждущий_клиента_диалог() -> None:
    from services import money_queue as mq

    assert mq.client_spoke_last([{"role": "user", "content": "есть?"}]) is True
    assert mq.client_spoke_last(
        [{"role": "user", "content": "есть?"},
         {"role": "assistant", "content": "да"}]) is False
