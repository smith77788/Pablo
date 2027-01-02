"""История сделки в мини-аппе — та же, что в боте (crm_activity).

Бот пишет в историю сделки «Сделка создана», смену стадии и заметки и
показывает их в карточке. Мини-апп историю не писал и не показывал: сделку,
созданную или передвинутую на доске, бот видел без истории, а заметку
можно было добавить только в боте. Теперь доска пишет те же строки теми же
словами, показывает историю в карточке сделки и принимает заметки.
"""
from __future__ import annotations

import ast
import asyncio
import os

import pytest

from tests.miniapp_source import miniapp_source

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER, STRANGER = 990871, 990872
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def test_stage_words_in_history_match_the_bot():
    with open(os.path.join(ROOT, "bot", "handlers", "crm.py"), encoding="utf-8") as f:
        tree = ast.parse(f.read())
    bot_labels = next(ast.literal_eval(n.value) for n in tree.body
                      if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "_STAGE_LABELS")
    from services.mini_app_broadcast import _DEAL_STAGE_LABELS
    assert _DEAL_STAGE_LABELS == bot_labels


def test_deal_card_loads_history_and_adds_notes():
    ui = miniapp_source()
    assert "dkDealHistory(id);" in ui
    assert "'/api/miniapp/crm/deal/' + id + '/activity'" in ui
    assert "'/api/miniapp/crm/deal/' + id + '/note', {method: 'POST'" in ui


@pytest.mark.skipif(not DSN, reason="нужна INFRAGRAM_TEST_DSN")
def test_history_is_written_read_and_owner_scoped():
    async def go():
        import asyncpg
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer
        from services import mini_app_api as M
        from services import mini_app_broadcast as B

        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        orig = M._get_uid
        who = {"uid": OWNER}
        M._get_uid = lambda r: who["uid"]
        try:
            await pool.execute("DELETE FROM crm_deals WHERE owner_id = ANY($1::bigint[])", [OWNER, STRANGER])
            alien = await pool.fetchval(
                "INSERT INTO crm_deals(owner_id, title, stage) VALUES($1,'Чужая','lead') RETURNING id", STRANGER)
            app = web.Application()
            B.setup_routes(app, pool)
            client = TestClient(TestServer(app))
            await client.start_server()
            try:
                r = await client.post("/api/miniapp/crm/deal", json={"title": "Подписка", "value": 10})
                assert r.status == 200, await r.text()
                deal = (await r.json())["deal_id"]
                r = await client.put(f"/api/miniapp/crm/deal/{deal}/stage", json={"stage": "proposal"})
                assert r.status == 200
                r = await client.post(f"/api/miniapp/crm/deal/{deal}/note", json={"note": "  Перезвонить в пятницу "})
                assert r.status == 200 and (await r.json())["item"]["note"] == "Перезвонить в пятницу"
                r = await client.get(f"/api/miniapp/crm/deal/{deal}/activity")
                notes = [i["note"] for i in (await r.json())["items"]]
                assert notes == ["Перезвонить в пятницу", "Стадия изменена на «📄 Предложение»", "Сделка создана"]

                for body in ({"note": ""}, {"note": "х" * 501}, {"note": 5}, ["note"]):
                    r = await client.post(f"/api/miniapp/crm/deal/{deal}/note", json=body)
                    assert r.status == 400
                # Чужая сделка: ни чтения, ни заметки, ни строки истории.
                r = await client.get(f"/api/miniapp/crm/deal/{alien}/activity")
                assert r.status == 404
                r = await client.post(f"/api/miniapp/crm/deal/{alien}/note", json={"note": "моё"})
                assert r.status == 404
                assert await pool.fetchval("SELECT count(*) FROM crm_activity WHERE deal_id=$1", alien) == 0
                # Чужой вход не читает мою историю.
                who["uid"] = STRANGER
                r = await client.get(f"/api/miniapp/crm/deal/{deal}/activity")
                assert r.status == 404
            finally:
                await client.close()
        finally:
            M._get_uid = orig
            await pool.execute("DELETE FROM crm_deals WHERE owner_id = ANY($1::bigint[])", [OWNER, STRANGER])
            await pool.close()

    asyncio.run(go())
