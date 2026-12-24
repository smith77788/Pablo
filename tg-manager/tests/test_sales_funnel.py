"""Воронка менеджера продаж по дням и по людям (services/sales_funnel)."""
import asyncio
import datetime as dt

from services import sales_funnel as sf


def run(c):
    return asyncio.new_event_loop().run_until_complete(c)


def test_дни_и_люди_приводятся_к_экрану():
    days = sf.shape_days([{"day": dt.date(2026, 12, 23), "dialogs": 5, "orders": 2, "paid": None}])
    assert days == [{"day": "23.12", "dialogs": 5, "orders": 2, "paid": 0}]
    ppl = sf.shape_people([{"user_id": 7, "name": "", "dialogs": 3, "orders": 1},
                           {"user_id": 8, "name": "Оля", "dialogs": 1, "orders": 0}])
    assert ppl[0]["name"] == "ID 7" and ppl[1]["name"] == "Оля"


def test_запросы_только_по_владельцу_и_менеджеру():
    seen = []

    class P:
        async def fetch(self, q, *a):
            seen.append((q, a))
            if "generate_series" in q:
                return [{"day": dt.date(2026, 12, 24), "dialogs": 1, "orders": 1, "paid": 1}]
            return []

    out = run(sf.funnel(P(), 3, 77, days=999))
    assert out["paid"] == 1 and out["people"] == []
    for q, a in seen:
        assert "owner_id=$2" in q and a[:3] == (3, 77, 60)


def test_сбой_чтения_не_ломает_статистику():
    class P:
        async def fetch(self, q, *a):
            raise RuntimeError("db down")

    assert run(sf.funnel(P(), 1, 2)) == {"days": [], "people": [], "paid": 0}


def test_карточка_товара_сохраняет_через_patch():
    import pathlib
    js = pathlib.Path(__file__).resolve().parent.parent.joinpath(
        "mini_app", "screens", "sales_manager.js").read_text(encoding="utf-8")
    assert "function spProduct(" in js and "onclick=\"spProduct(" in js
    assert "'/api/miniapp/sales/product/' + prid, { method: 'PATCH'" in js
    for key in ("related_skus", "stock_qty", "variants", "in_stock", "description"):
        assert key + ":" in js.split("async function spSaveProduct")[1].split("async function spDelProduct")[0]
