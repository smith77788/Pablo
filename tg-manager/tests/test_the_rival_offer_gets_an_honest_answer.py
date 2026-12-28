"""Ответ на чужое предложение: «а там дешевле» без скидок вне потолка (№17).

Клиент присылает чужое предложение, и менеджер замолкает: скидку обещать
боязно, промолчать — отдать заказ. Теперь бот считает, что МОЖНО ответить в
пределах потолка скидки владельца, и отдаёт готовый ответ менеджеру.

Здесь стерегутся границы, нарушение которых стоило бы владельцу денег:

  * цена ниже потолка владельца не предлагается НИКОГДА;
  * нулевой потолок означает «цену не трогаем»;
  * чужая цена не придумывается: не видно — так и сказано;
  * бот ничего не отправляет клиенту — ответ адресован менеджеру.
"""
from __future__ import annotations

import pathlib

from services import rival_offer as ro

ROOT = pathlib.Path(__file__).resolve().parents[1]
PERSONA = {"currency": "uah", "discount_max_percent": 20,
           "order_rules": "Отдаём в день заказа, меняем без вопросов 14 дней"}
PRODUCT = {"name": "Кроссовки Nike", "price_cents": 300000}


def test_чужая_цена_читается_и_не_выдумывается():
    assert ro.price_from_text("Кроссовки Nike 2 500 грн, размер 42") == 250000
    assert ro.price_from_text("цена 1200") == 120000
    assert ro.price_from_text("просто смотрите какие красивые") is None
    assert ro.price_from_text("") is None


def test_ниже_потолка_владельца_не_опускаемся():
    # потолок 20% от 3000 → не ниже 2400
    assert ro.floor_cents(300000, 20) == 240000
    hold = ro.verdict(300000, 100000, 20)
    assert hold["kind"] == "hold" and hold["offer_cents"] == 240000
    assert hold["offer_cents"] >= hold["floor_cents"]
    for rival in range(0, 400000, 25000):
        v = ro.verdict(300000, rival, 20)
        assert v["offer_cents"] >= v["floor_cents"], (rival, v)


def test_нулевой_потолок_значит_цену_не_трогаем():
    v = ro.verdict(300000, 100000, 0)
    assert v["kind"] == "hold" and v["offer_cents"] == 300000


def test_сравняться_можно_только_в_пределах_потолка():
    assert ro.verdict(300000, 250000, 20)["kind"] == "match"
    assert ro.verdict(300000, 250000, 10)["kind"] == "hold"
    assert ro.verdict(200000, 250000, 10)["kind"] == "cheaper"


def test_ответ_менеджеру_честен_и_ничего_не_шлёт_клиенту():
    text = ro.advice(PRODUCT, 250000, PERSONA)
    assert "у них" in text and "у нас" in text and "потолок скидки" in text
    assert "бот клиенту ничего не писал" in text.lower()
    hold = ro.advice(PRODUCT, 100000, PERSONA)
    assert "ниже" in hold.lower() and "2400.00" in hold, hold
    assert "Отдаём в день заказа" in hold, "ответ без скидки должен опираться на слова владельца"
    blind = ro.advice(PRODUCT, 0, PERSONA)
    assert "не видно" in blind


def test_имя_товара_экранируется():
    text = ro.advice({"name": "<b>Кроссовки</b>", "price_cents": 300000}, 250000, PERSONA)
    assert "<b>Кроссовки</b>" not in text


def test_дверь_заведена_в_проде():
    main = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "rival_offer_handler.router" in main, "/rival не включён в бота"
    h = (ROOT / "bot" / "handlers" / "rival_offer.py").read_text(encoding="utf-8")
    assert "Клиенту я ничего не отправляю" in h, (
        "менеджеру надо прямо сказать, что бот клиенту не пишет")
    src = (ROOT / "services" / "rival_offer.py").read_text(encoding="utf-8")
    assert "discount_max_percent" in src, "потолок скидки должен браться из настроек владельца"
