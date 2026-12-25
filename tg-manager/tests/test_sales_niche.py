"""Сценарий под нишу при запуске менеджера продаж (services/sales_niche)."""
import asyncio
import pathlib

from services import bot_sales_persona as bsp
from services import sales_niche as sn


def test_сценарий_заполняет_только_пустые_поля():
    out = sn.plan("clothes", {"tone": "мой тон", "order_fields": None})
    assert "tone" not in out and "размер" in out["order_rules"]
    assert out["order_fields"] == ["Имя", "Телефон", "Адрес доставки"]
    assert sn.plan("unknown", {}) == {} and sn.plan("", {}) == {}


def test_в_сценарии_нет_выдуманных_фактов_о_бизнесе():
    for key, n in sn.NICHES.items():
        for text in n["fields"].values():
            assert not any(ch.isdigit() for ch in text), f"{key}: цифры в правилах — это факты владельца"


def test_применение_пишет_поля_и_отдаёт_примеры(monkeypatch):
    seen = {}

    async def upd(pool, pid, owner, **fields):
        seen.update(fields, pid=pid, owner=owner)

    monkeypatch.setattr(bsp, "update_persona", upd)
    r = asyncio.new_event_loop().run_until_complete(
        sn.apply(None, {"id": 5, "owner_id": 7}, 7, "services"))
    assert seen["pid"] == 5 and seen["owner"] == 7 and "дату и время" in seen["order_rules"]
    assert r["price_example"] and r["delivery_example"] == "" and "order_fields" in r["applied"]


def test_мастер_знает_все_ниши():
    js = pathlib.Path(__file__).resolve().parent.parent.joinpath(
        "mini_app", "screens", "sales_manager.js").read_text(encoding="utf-8")
    for key in sn.NICHES:
        assert "['" + key + "'," in js
    assert "/niche'" in js
