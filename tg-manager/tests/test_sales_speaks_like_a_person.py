"""Менеджер продаж говорит как живой продавец и не шлёт служебных строк.

Живая проверка владельца 23.12.2026 (диалог @Druzhev):
  • на «Как происходит заказ и доставка?» продавец сразу спросил город, потом
    вывалил три доставки с ценами («Москва под нашим полным контролем»), а на
    сам вопрос ответил только после переспроса;
  • под ответом с ценой отдельным сообщением уходило «✓ Цена сверена с прайсом
    магазина» — служебная пометка, клиенту она ни к чему.
"""
from __future__ import annotations

import os

from services import bot_sales_persona as bsp

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DELIVERY = [{"name": "Яндекс", "price_cents": 300000, "eta": "от 30 минут"},
            {"name": "СДЭК", "price_cents": 500000}]


def _prompt(**persona):
    p = {"name": "Дмитрий", "currency": "RUB", **persona}
    return bsp.build_system_prompt(p, [{"name": "Товар", "price_cents": 100000}],
                                   {}, [], DELIVERY, [])


def test_сначала_ответ_на_вопрос_а_не_встречный_вопрос():
    s = _prompt()
    assert "Сначала ответь на тот вопрос, который задал клиент" in s
    assert "а не встречным вопросом" in s
    assert "когда клиент выбирает способ или спрашивает про цену доставки" in s


def test_простые_слова_без_пафоса_и_нарочных_ошибок():
    s = _prompt()
    assert "Ошибайся в меру живости" not in s, "отсюда «Уточните пожалуйста в каком…»"
    assert "Пиши грамотно" in s
    assert "под нашим полным контролем" in s  # названо как пример, чего не говорить
    assert "отреагируй на слова клиента (согласись, посочувствуй" not in s


def test_порядок_заказа_по_настройкам_есть_в_промпте():
    s = _prompt(payment_via_operator=True, order_fields=["Имя", "Телефон"])
    assert ("Как у нас проходит заказ (так и объясняй, если спросят): клиент выбирает "
            "товар и пишет сюда; ты уточняешь количество и берёшь имя, телефон; для оплаты "
            "подключается менеджер; доставка: Яндекс, СДЭК.") in s
    assert "ты даёшь реквизиты для оплаты" in bsp.order_process_line(
        {"payment_details": "карта 0000"}, ["Телефон"], [])
    assert bsp.order_process_line({}, ["Телефон"], None).endswith(
        "по оплате свяжется менеджер; дальше — доставка.")
    assert "Как у нас проходит заказ" not in _prompt(can_take_orders=False)


def test_служебная_строка_о_сверке_цены_клиенту_не_уходит():
    reply = "Яндекс — 3000 ₽, СДЭК — 5000 ₽.\n\n" + bsp.LEGACY_SEAL
    assert bsp.strip_legacy_seal(reply) == "Яндекс — 3000 ₽, СДЭК — 5000 ₽."
    assert bsp.strip_legacy_seal("Без цены") == "Без цены"
    src = open(os.path.join(ROOT, "services", "bot_sales_persona.py"), encoding="utf-8").read()
    i = src.index("async def handle_incoming")
    body = src[i:]
    assert "sales_seal.seal_line" not in src and "reply = strip_legacy_seal(reply)" in body
    assert not os.path.exists(os.path.join(ROOT, "services", "sales_seal.py"))
    js = open(os.path.join(ROOT, "mini_app", "screens", "sales_manager.js"), encoding="utf-8").read()
    assert "price_seal" not in js, "переключатель печати больше ничего не делает"


def test_старая_строка_в_истории_не_учит_модель_писать_её():
    dialog = {"history": [{"role": "user", "content": "Сколько доставка?"},
                          {"role": "assistant", "content": "СДЭК — 5000 ₽.\n\n" + bsp.LEGACY_SEAL},
                          {"role": "assistant", "content": bsp.LEGACY_SEAL}]}
    msgs = bsp._history_messages(dialog)
    assert msgs == [{"role": "user", "content": "Сколько доставка?"},
                    {"role": "assistant", "content": "СДЭК — 5000 ₽."}]


def test_не_выдаёт_себя_за_человека():
    """Решение владельца 23.12.2026: на искренний вопрос «вы бот?» — честный ответ."""
    s = _prompt()
    assert "Ты РЕАЛЬНЫЙ живой человек" not in s
    assert "Никогда не говори, что ты ИИ" not in s
    assert "ответь честно, что ты ИИ-помощник магазина" in s
    assert "Не называй себя человеком" in s
