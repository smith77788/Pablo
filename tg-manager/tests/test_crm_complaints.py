"""Жалобы за месяц: темы, группы по товару, порог, приватность строки, сводка."""
import asyncio
import json
from pathlib import Path

from services import crm_complaints as cc
from services import crm_weekly


def test_topic_detection():
    assert cc.topic("Курьер опоздал на два дня") == "доставка"
    assert cc.topic("Доставка ужасная") == "доставка"
    assert cc.topic("Пришёл брак") == "качество"
    assert cc.topic("ручка сломалась через день") == "качество"
    assert cc.topic("Носок порван") == "качество"
    assert cc.topic("Чайник не работает") == "качество"
    assert cc.topic("брак, и курьер опоздал") == "качество"
    assert cc.topic("Не тот размер, мал") == "размер"
    assert cc.topic("Платье велико") == "размер"
    assert cc.topic("ждал две недели") == "сроки"
    assert cc.topic("очень долго") == "сроки"
    assert cc.topic("Цвет не тот") == "не тот товар"
    assert cc.topic("прислали не тот") == "не тот товар"
    assert cc.topic("дорого") == "другое"
    assert cc.topic("мало информации на сайте") == "другое"
    assert cc.topic(None) == "другое"


def test_products_parses_list_and_json_string():
    assert cc.products([{"name": " Свеча ", "qty": 1}, {"name": "свеча"}, {"x": 1}, "bad"]) == ["Свеча"]
    assert cc.products(json.dumps([{"name": "Мыло", "qty": 2, "price_cents": 100}])) == ["Мыло"]
    assert cc.products("not json") == []
    assert cc.products(None) == []
    assert len(cc.products([{"name": "я" * 100}])[0]) == cc.NAME_MAX


def _sample():
    candle = [{"name": "Свеча", "qty": 1, "price_cents": 50000}]
    return [
        {"contact_id": "a", "text": "Свеча сломалась", "items": json.dumps(candle)},
        {"contact_id": "b", "text": "брак", "items": candle},
        {"contact_id": "b", "text": "опять брак", "items": candle},
        {"contact_id": "c", "text": "фитиль порван", "items": [{"name": "свеча"}]},
        {"contact_id": "d", "text": "курьер так и не приехал", "items": None},
        {"contact_id": "e", "text": "доставка опоздала", "items": [{"name": "Мыло"}]},
        {"contact_id": "f", "text": "просто недоволен", "items": None},
    ]


def test_groups_by_product_and_topic_counting_clients():
    gs = cc.groups(_sample())
    assert gs[0] == {"kind": "product", "name": "Свеча", "clients": 3, "topic": "качество"}
    assert {"kind": "topic", "name": "доставка", "clients": 2, "topic": "доставка"} in gs
    # «качество» целиком повторяет группу «Свеча» — второй раз не называем
    assert not any(g["kind"] == "topic" and g["name"] == "качество" for g in gs)
    # «Мыло» — один клиент, ниже порога
    assert not any(g["name"] == "Мыло" for g in gs)


def test_threshold_one_client_many_complaints_is_not_enough():
    one = [{"contact_id": "a", "text": "брак", "items": [{"name": "Свеча"}]}] * 5
    assert cc.groups(one) == []
    assert cc.line(cc.groups(one)) is None
    assert cc.line([]) is None


def test_line_text_and_task():
    t = cc.line(cc.groups(_sample()))
    assert t.startswith("🛠 Жалобы за месяц: «Свеча» — 3 клиента, чаще про качество; доставка — 2 клиента.")
    assert "Задание поставщику или курьеру: проверить партию «Свеча» и сроки доставки." in t


def test_line_has_no_names_or_quotes():
    data = [{"contact_id": "a", "name": "Иван Петров", "text": "Свеча сломалась, позор!", "items": [{"name": "Свеча"}]},
            {"contact_id": "b", "name": "Мария", "text": "брак, верните деньги", "items": [{"name": "Свеча"}]}]
    t = cc.line(cc.groups(data))
    assert t
    for bad in ("Иван", "Петров", "Мария", "позор", "верните"):
        assert bad not in t


def test_line_escapes_product_names():
    gs = [{"kind": "product", "name": "<b>Свеча</b> & Ко", "clients": 2, "topic": "размер"}]
    t = cc.line(gs)
    assert "&lt;b&gt;Свеча&lt;/b&gt; &amp; Ко" in t and "<b>" not in t
    assert "сверить размеры" in t and "поставщику" in t


def test_plural_and_max_two_groups():
    gs = [{"kind": "topic", "name": "сроки", "clients": 5, "topic": "сроки"},
          {"kind": "topic", "name": "размер", "clients": 21, "topic": "размер"},
          {"kind": "topic", "name": "доставка", "clients": 2, "topic": "доставка"}]
    t = cc.line(gs)
    assert "сроки — 5 клиентов" in t and "размер — 21 клиент" in t and "доставка" not in t


class _Pool:
    def __init__(self, unhappy, lost):
        self.unhappy, self.lost = unhappy, lost

    async def fetch(self, sql, *args):
        if "crm_aftercare_marks" in sql:
            assert "kind = 'unhappy'" in sql and "INTERVAL '30 days'" in sql
            return self.unhappy
        if "contact_crm_activity" in sql:
            return self.lost
        return []


def test_report_uses_only_topical_lost_reasons():
    unhappy = [{"contact_id": "a", "text": "доставка сорвалась", "items": None}]
    lost = [{"contact_id": "b", "text": "курьер не приехал", "items": None},
            {"contact_id": "c", "text": "дорого", "items": None},
            {"contact_id": "d", "text": "передумал", "items": None}]
    t = asyncio.run(cc.weekly_line(_Pool(unhappy, lost), 1))
    assert t and "доставка — 2 клиента" in t
    assert asyncio.run(cc.weekly_line(_Pool(unhappy, lost[2:]), 1)) is None


def test_weekly_wiring():
    root = Path(cc.__file__).parents[1]
    src = Path(cc.__file__).read_text()
    assert "anthropic" not in src and "send_message" not in src
    assert "crm_complaints" in (root / "services/crm_weekly.py").read_text()
    t = crm_weekly.digest_text({"complaints": "🛠 Жалобы за месяц: доставка — 2 клиента."})
    assert t and "🛠 Жалобы за месяц" in t
