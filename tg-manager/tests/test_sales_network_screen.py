"""Экран «Сеть Infragram» продавца (services/mini_app_sales_network, mini_app/sales_network.js)."""
import asyncio
from pathlib import Path

import pytest

from services import mini_app_sales_network as sn

APP = Path(__file__).resolve().parents[1] / "mini_app"


class _Pool:
    def __init__(self):
        self.calls = []

    async def fetchrow(self, q, *a):
        if "FROM seller_public" in q:
            return {"published": True, "in_search": False, "join_lead": True}
        return {"done": 12, "buyers": 9}

    async def fetch(self, q, *a):
        return [{"id": 3, "name": "Ника", "username": "shop_bot", "products": 4}]

    async def execute(self, q, *a):
        self.calls.append((q, a))


def test_состояние_экрана():
    d = asyncio.run(sn.state(_Pool(), 7))
    assert d["published"] and not d["in_search"] and d["join_lead"]
    assert d["done"] == 12 and d["shops"][0]["bot"] == "shop_bot"


def test_переключатель_пишет_нужный_флаг():
    p = _Pool()
    asyncio.run(sn.set_flag(p, 7, "in_search", True))
    assert "in_search" in p.calls[0][0] and p.calls[0][1] == (7, True)
    with pytest.raises(ValueError):
        asyncio.run(sn.set_flag(p, 7, "drop_table", True))


def test_экран_открывается_с_главной_продаж_и_экранирует_имена():
    js = (APP / "sales_network.js").read_text(encoding="utf-8")
    home = (APP / "screens" / "sales_manager.js").read_text(encoding="utf-8")
    assert "import(new URL('sales_network.js', document.baseURI)).then(m => m.openSalesNetwork()" in home
    assert "tool('🔎', 'Сеть Infragram', 'infragram')" in home
    assert "esc(s.name)" in js and "esc(s.bot)" in js
