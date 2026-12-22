"""Общая карта спроса (services/sales_market.py)."""
import os

from services import sales_market as mk


def test_город():
    assert mk.clean_city("  киев  ") == "Киев" and mk.clean_city("") == ""


def test_поставщики_и_свой_товар():
    groups = [{"phrase": "гречневый хлеб", "people": 9, "shops": 3, "price_cents": 8000},
              {"phrase": "овсяный раф", "people": 6, "shops": 4, "price_cents": None}]
    supply = [{"name": "Хлеб гречневый", "owner_id": 2, "shop": "Пекарня", "bot": "bake_bot"},
              {"name": "Хлеб гречневый", "owner_id": 2, "shop": "Пекарня", "bot": "bake_bot"},
              {"name": "Раф овсяный", "owner_id": 1, "shop": "Моя", "bot": "my_bot"}]
    out = mk.attach_supply(groups, supply, owner_id=1)
    assert out[0]["sellers"] == [{"shop": "Пекарня", "bot": "bake_bot"}] and not out[0]["you_sell"]
    assert out[1]["you_sell"] and out[1]["sellers"] == []


def test_порог_анонимности_в_запросе():
    assert mk.MIN_SHOPS >= 3 and mk.MIN_PEOPLE >= 5
    assert "HAVING count(DISTINCT d.owner_id) >= $3" in mk._GROUPS_SQL
    assert "p.share_demand" in mk._GROUPS_SQL and "p.share_demand" in mk._SUPPLY_SQL


def test_экран():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    js = open(os.path.join(root, "mini_app", "screens", "sales_manager.js"), encoding="utf-8").read()
    assert "'/api/miniapp/sales/market'" in js
