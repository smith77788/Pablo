"""Заказ, который принял бот-продавец, владелец может вести из мини-аппа.

Экран «📦 Заказы» был читающим: бот принимал заказы, а владелец мог только
смотреть. Ручка правки (`PATCH /api/miniapp/sales/order/{oid}`) при этом жила в
продукте с самого начала — её не звал ни один экран. То есть «подтвердить»,
«передать оператору» и «выполнен» существовали в базе и не существовали для
человека: состояние заказа менялось только из диалога бота.

Заодно закрыты две вещи рядом:

  * состояние было СТРОКОЙ без проверки (у колонки нет ни CHECK, ни enum,
    schema_v204) — непроверенное значение легло бы в базу и выпало бы из чипов
    фильтра и из сигнала покупки виртуального слоя;
  * подписи состояний экран держал своей копией словаря, а значит печатал
    машинное слово всему, чего в ней нет. Подписи теперь на сервере
    (`ORDER_STATUSES`), как `FIELD_LABELS` и `ACTIVITY_LABELS` рядом;
  * дверь принимала ЛЮБОЕ поле белого списка движка — сумму, состав, скидку.
    Это то, о чём договорились бот и покупатель; правка из приложения сделала
    бы заказ и переписку разными документами. Экран правит ровно состояние и
    заметку, и дверь принимает ровно их.
"""
import re

from tests.miniapp_source import py_function

import services.bot_sales_persona as bsp


def _screen() -> str:
    import pathlib
    return (pathlib.Path(__file__).resolve().parent.parent
            / "mini_app" / "screens" / "sales_manager.js").read_text(encoding="utf-8")


def test_the_statuses_are_one_closed_list_with_russian_labels():
    # «shipping» ставит человек из команды продавца
    # (sales_orders.STAFF_STATUSES), и без него закрытый список запирал
    # обычную отправку заказа: update_order отвечал «unknown order status».
    assert set(bsp.ORDER_STATUSES) == {"new", "confirmed", "handoff",
                                       "shipping", "cancelled", "done"}
    from services import sales_orders as so
    assert set(so.STAFF_STATUSES) <= set(bsp.ORDER_STATUSES), (
        "состояние, которое ставит команда, обязано быть в закрытом списке")
    for key, label in bsp.ORDER_STATUSES.items():
        assert re.search(r"[А-Яа-я]", label), key
    # Незнакомое состояние не придумывается, но и не печатается голым.
    assert bsp.order_status_ru("new") == bsp.ORDER_STATUSES["new"]
    assert "weird" in bsp.order_status_ru("weird")
    assert bsp.order_status_ru(None)


def test_an_unknown_status_never_reaches_the_column():
    fn = py_function("services/bot_sales_persona.py", "update_order")
    assert "ORDER_STATUSES" in fn
    assert "raise ValueError" in fn
    # Проверка стоит ДО сборки запроса, иначе она ничего не защищает.
    assert fn.index("ORDER_STATUSES") < fn.index("sets, args")


def test_the_door_takes_only_the_status_and_the_note():
    fn = py_function("services/mini_app_sales.py", "sp_order_update")
    assert "**d" not in fn, "дверь снова принимает любое поле движка"
    assert '"status" in d' in fn and '"note" in d' in fn
    for forbidden in ("total_cents", "discount_cents", "items", "currency"):
        assert forbidden not in fn, forbidden
    assert "Неизвестное состояние заказа" in fn
    assert "Нечего менять" in fn


def test_the_list_hands_the_labels_and_the_filter_to_the_screen():
    fn = py_function("services/mini_app_sales.py", "sp_orders")
    assert '"statuses": _bsp.ORDER_STATUSES' in fn
    assert "status_ru" in fn
    # Чужое значение среза — отказ, а не молча весь список.
    assert "Неизвестное состояние заказа" in fn


def test_the_screen_can_change_a_status_and_write_a_note():
    src = _screen()
    assert "function spOrdSetStatus" in src
    assert "function spOrdNote" in src
    assert "'/api/miniapp/sales/order/'" in src
    assert "method: 'PATCH'" in src
    assert "spOrdSetStatus(" in src and "spOrdNote(" in src
    # Список предлагаемых состояний — только серверный.
    assert "SP_ORD_STATUSES" in src
    assert "🆕 новый" not in src, "на экране снова своя копия подписей"


def test_the_screen_filters_by_status_and_says_so_when_empty():
    src = _screen()
    assert "function spOrdFilter" in src
    assert "'&status=' + encodeURIComponent(SP_ORD_FILTER)" in src
    assert "В этом состоянии заказов нет" in src
    # Чипы рисуются и на пустом срезе, иначе из него нечем выйти.
    body = src[src.index("async function spOrders(pid, keep)"):]
    assert body.index("const chips") < body.index("if (!orders.length)")
