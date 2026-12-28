"""Изобретение №44: каталог открыт чужим ИИ-ассистентам, клиенты — нет.

Границы, которые здесь стерегутся:

  * наружу уходит только то, что владелец сам опубликовал;
  * в выдаче нет ни одного данного о клиентах;
  * цена отдаётся как внесена, в своей валюте, и не придумывается;
  * чего нет в наличии — помечено, а не спрятано;
  * чужой ассистент заказ не оформляет: подтверждает человек в Telegram;
  * ассистенту прямо сказано, чего в каталоге нет.
"""
from __future__ import annotations

import json
import pathlib

from services import ai_catalog as ac

ROOT = pathlib.Path(__file__).resolve().parents[1]

PAGE = {
    "company_name": "Шиномонтаж на Левом",
    "company_about": "Сезонная смена и ремонт",
    "city": "Киев",
    "contact_url": "https://t.me/shina_bot?start=site",
    "products": [
        {"name": "Смена комплекта", "description": "R16", "price_cents": 90000,
         "currency": "UAH", "in_stock": True},
        {"name": "Хранение", "description": "сезон", "price_cents": 0,
         "currency": "UAH", "in_stock": False},
    ],
}


def test_цена_отдаётся_как_внесена():
    assert ac.price_of({"price_cents": 90000, "currency": "UAH"}) == {"amount": 900.0,
                                                                     "currency": "UAH"}
    assert ac.price_of({"price_cents": 0, "currency": "UAH"}) is None, "нет цены — не ноль"


def test_чего_нет_в_наличии_помечено_а_не_спрятано():
    data = ac.catalog_of(PAGE, PAGE["contact_url"])
    names = [i["name"] for i in data["items"]]
    assert "Хранение" in names, "товар не прячем"
    gone = [i for i in data["items"] if i["name"] == "Хранение"][0]
    assert gone["in_stock"] is False and gone["price"] is None


def test_чужой_ассистент_заказ_не_оформляет():
    data = ac.catalog_of(PAGE, PAGE["contact_url"])
    assert data["order"]["assistant_may_order"] is False
    assert data["order"]["url"] == PAGE["contact_url"], "подтверждает человек в Telegram"


def test_сказано_чего_в_каталоге_нет():
    data = ac.catalog_of(PAGE, PAGE["contact_url"])
    assert "скидки" in data["not_in_catalog"] and "сроки доставки" in data["not_in_catalog"]
    assert "не сообщайте покупателю как факт" in data["note"]


def test_в_выдаче_нет_ничего_о_клиентах():
    page = dict(PAGE, personal=True, bot_id=777)
    raw = json.dumps(ac.catalog_of(page, page["contact_url"]), ensure_ascii=False).lower()
    for leak in ("customer", "клиент", "телефон", "phone", "chat_id", "personal", "777"):
        assert leak not in raw, f"наружу просочилось: {leak}"


def test_визитка_ведёт_на_свой_же_каталог():
    man = ac.manifest_of("https://app.example", "abcdef12", PAGE)
    assert man["catalog_url"] == "https://app.example/ai/abcdef12/catalog.json"
    assert man["human_page"] == "https://app.example/p/abcdef12"
    assert man["read_only"] is True and man["contains_customer_data"] is False


def test_чужой_адрес_не_принимается():
    import asyncio

    assert asyncio.run(ac.page_of(None, "../../etc/passwd")) is None
    assert asyncio.run(ac.page_of(None, "")) is None


def test_двери_каталога_заведены_в_мини_аппе():
    links = (ROOT / "services" / "mini_app_links.py").read_text(encoding="utf-8")
    assert "ai_catalog.setup_routes" in links
    service = (ROOT / "services" / "ai_catalog.py").read_text(encoding="utf-8")
    assert '/ai/{slug}/catalog.json' in service and '/ai/{slug}/manifest.json' in service


class _Pool:
    """Витрина владельца: опубликована или нет. Ничего больше наружу не знает."""

    def __init__(self, published: bool):
        self.published = published

    async def fetchval(self, sql, *args):
        return 5001 if self.published else None

    async def fetchrow(self, sql, *args):
        return {"id": 7, "company_name": "Шиномонтаж на Левом",
                "company_about": "Сезонная смена", "city": "Киев",
                "bot_id": 777, "username": "shina_bot"}

    async def fetch(self, sql, *args):
        return [dict(PAGE["products"][0])]


def _get(published: bool, path: str):
    import asyncio

    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    async def _run():
        app = web.Application()
        ac.setup_routes(app, _Pool(published))
        async with TestClient(TestServer(app)) as client:
            resp = await client.get(path)
            body = await resp.json()
            return resp.status, body

    return asyncio.run(_run())


def test_неопубликованная_витрина_не_отдаётся_вовсе():
    status, body = _get(False, "/ai/abcdef12/catalog.json")
    assert status == 404 and body == {"error": "not_found"}
    assert _get(False, "/ai/abcdef12/manifest.json")[0] == 404


def test_опубликованная_витрина_отдаётся_машинно():
    status, body = _get(True, "/ai/abcdef12/catalog.json")
    assert status == 200
    assert body["schema"] == "infragram.catalog.v1"
    assert body["items"][0]["price"] == {"amount": 900.0, "currency": "UAH"}
    assert body["order"]["assistant_may_order"] is False
    assert "клиент" not in json.dumps(body, ensure_ascii=False).lower()
