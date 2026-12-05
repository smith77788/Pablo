"""Доска сделок: сумму сделки раньше можно было задать только внутри карточки
контакта (CRM → «Сумма сделки»). На самой доске, где владелец работает со
сделками каждый день, она лишь показывалась. Теперь всплывающая карточка на
доске (dkOpenCard) даёт поле суммы + валюту и сохраняет тем же эндпойнтом, что
карточка контакта, обновляя суммы колонки по валютам по месту.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = (ROOT / "mini_app/screens/deals_board.js").read_text(encoding="utf-8")


def _fn(name):
    m = re.search(r"\n(?:async )?function " + name + r"\([\s\S]*?\n}\n", DB)
    assert m, name
    return m.group(0)


def test_card_popup_has_value_and_currency_inputs():
    body = _fn("dkOpenCard")
    assert "dk-card-value" in body
    assert "dk-card-cur" in body
    # валюта берётся из общего списка карточки контакта, а не хардкодится
    assert "crmCurrencyOptions(c.currency)" in body
    assert "dkSaveCardValue(" in body


def test_save_posts_value_and_currency_to_crm_endpoint():
    body = _fn("dkSaveCardValue")
    assert "/api/miniapp/uch/contacts/' + cid + '/crm'" in body
    assert "method: 'POST'" in body
    assert "deal_value" in body and "currency" in body
    assert "reportValidity()" in body and "valueAsNumber" in body


def test_save_updates_per_currency_column_totals_in_place():
    body = _fn("dkSaveCardValue")
    # суммы колонки считаются по валютам (by_currency) — старую вычесть, новую
    # прибавить, иначе шапка колонки врёт до перезагрузки
    assert "by_currency" in body
    assert "Math.max(0," in body
    assert "card.deal_value = deal_value" in body


def test_contact_amount_round_trips_via_signed_owner_routes():
    import asyncio
    import os

    import pytest

    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("requires an isolated, migrated INFRAGRAM_TEST_DSN")

    async def run():
        import asyncpg
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer

        from config import BOT_TOKEN
        from services import mini_app_deals_board, mini_app_uch
        from services.mini_app_auth import make_token

        owner, other = 87120069, 87120070

        def auth(uid):
            return {"Authorization": "Bearer " + make_token(uid, BOT_TOKEN)}

        async with asyncpg.create_pool(dsn, min_size=1, max_size=2) as pool:
            cid = await pool.fetchval(
                "INSERT INTO unified_contacts(owner_id, display_name) VALUES ($1,'Amount fixture') RETURNING id",
                owner,
            )
            try:
                app = web.Application()
                mini_app_uch.setup_routes(app, pool)
                mini_app_deals_board.setup_routes(app, pool)
                path = f"/api/miniapp/uch/contacts/{cid}/crm"
                async with TestClient(TestServer(app)) as client:
                    body = {"currency": "GBP", "deal_value": 55.75}
                    async with client.post(path, headers=auth(other), json=body) as response:
                        assert response.status == 404
                    async with client.post(path, json=body) as response:
                        assert response.status == 401
                    async with client.post(path, headers=auth(owner), json=body) as response:
                        assert response.status == 200, await response.text()
                        assert (await response.json())["crm"]["deal_value"] == 55.75
                    async with client.get("/api/miniapp/crm/board", headers=auth(owner)) as response:
                        assert response.status == 200, await response.text()
                        data = await response.json()
                        lead = next(column for column in data["columns"] if column["stage"] == "lead")
                        assert lead["by_currency"] == {"GBP": 55.75}
                        assert lead["cards"][0]["contact_id"] == str(cid)
                    async with client.get("/api/miniapp/crm/board", headers=auth(other)) as response:
                        assert response.status == 200 and (await response.json())["total"] == 0
            finally:
                await pool.execute("DELETE FROM unified_contacts WHERE id=$1", cid)

    asyncio.run(run())
