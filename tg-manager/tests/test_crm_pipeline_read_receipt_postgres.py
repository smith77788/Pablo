"""Owner-signed pipeline reads distinguish confirmed zero from unavailable data."""
import asyncio
import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from services import crm_bot_attribution, crm_promises, mini_app_api, mini_app_uch
from services.contacts_hub import crm_engine
from services.mini_app_deals_board import load_board
from services.mini_app_auth import make_token
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401

OWNER = 873091
OTHER = 873092
PRIVATE = "SYNTHETIC_PRIVATE_PIPELINE_EXCEPTION"


async def seed(pool, owner):
    cid = await pool.fetchval(
        "INSERT INTO unified_contacts(owner_id,first_name) VALUES($1,'Synthetic') RETURNING id",
        owner)
    await pool.execute(
        "INSERT INTO contact_crm(owner_id,contact_id,stage,deal_value,currency) VALUES($1,$2,'lead',100,'USD')",
        owner, cid)
    await pool.execute(
        "INSERT INTO crm_promises(owner_id,contact_id,who,text,due_at,fingerprint) "
        "VALUES($1,$2,'us','Synthetic',now()-interval '1 day','p')", owner, cid)
    await pool.execute(
        "INSERT INTO crm_wishes(owner_id,contact_id,item,notify,fingerprint) "
        "VALUES($1,$2,'Synthetic',true,'w')", owner, cid)


@pytest.mark.asyncio
@pytest.mark.parametrize("table", ["crm_promises", "crm_wishes"])
async def test_real_missing_counter_table_not_successful_zero(migrated_local_dsn, monkeypatch, caplog, table):
    secret = "100000:synthetic-pipeline"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=10) as pool:
        await seed(pool, OWNER)
        await seed(pool, OTHER)
        app = web.Application()
        mini_app_uch.setup_routes(app, pool)
        def auth(uid):
            return {"Authorization": "Bearer " + make_token(uid, secret, sid="pipeline")}
        path = "/api/miniapp/uch/crm/pipeline"
        async with TestClient(TestServer(app)) as client:
            assert (await client.get(path)).status == 401
            initial = await client.get(path, headers=auth(OWNER))
            assert initial.status == 200
            before = await initial.json()
            assert before["total"] == before["promises_broken"] == before["wishes_waiting"] == 1
            other = await (await client.get(path, headers=auth(OTHER+1))).json()
            assert other["total"] == other["promises_broken"] == other["wishes_waiting"] == 0
            # Disposable database only; fails the actual SQL query, not the handler.
            await pool.execute(f"ALTER TABLE {table} RENAME TO {table}_fixture_hidden")
            try:
                failed = await client.get(path, headers=auth(OWNER))
                body = await failed.json()
                assert failed.status == 503
                assert body.get("code") == "unavailable" and "stages" not in body and "total" not in body
                board = await load_board(pool, OWNER, 10)
                assert board["total"] == 1
                lead = next(col for col in board["columns"] if col["stage"] == "lead")
                assert lead["count"] == 1 and lead["by_currency"] == {"USD": 100.0}
            finally:
                await pool.execute(f"ALTER TABLE {table}_fixture_hidden RENAME TO {table}")
            recovered = await client.get(path, headers=auth(OWNER))
            assert recovered.status == 200
            assert await recovered.json() == before
        assert "Traceback" not in caplog.text and "does not exist" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["wishes", "promises", "both", "bot", "malformed", "main"])
async def test_pipeline_errors_are_typed_and_private(migrated_local_dsn, monkeypatch, caplog, source):
    secret = "100000:synthetic-pipeline-private"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    calls = []
    async def fail(pool, owner_id):
        calls.append(owner_id)
        raise RuntimeError(PRIVATE)
    async def malformed(pool, owner_id):
        calls.append(owner_id)
        return False
    if source in ("wishes", "both"):
        monkeypatch.setattr(crm_promises, "count_wish_waiting", fail)
    if source in ("promises", "both"):
        monkeypatch.setattr(crm_promises, "count_broken", fail)
    if source == "bot":
        monkeypatch.setattr(crm_bot_attribution, "report", fail)
    if source == "malformed":
        monkeypatch.setattr(crm_promises, "count_wish_waiting", malformed)
    if source == "main":
        monkeypatch.setattr(crm_engine, "count_crm_cold", fail)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=10) as pool:
        await seed(pool, OWNER)
        app = web.Application()
        mini_app_uch.setup_routes(app, pool)
        path = "/api/miniapp/uch/crm/pipeline"
        headers = {"Authorization": "Bearer " + make_token(OWNER, secret, sid="pipeline")}
        async with TestClient(TestServer(app)) as client:
            assert (await client.get(path)).status == 401
            assert not calls
            response = await client.get(path, headers=headers)
            body = await response.json()
        assert calls and set(calls) == {OWNER}
        if source == "bot":
            assert response.status == 200 and body["won_by_bot_30d"] is None
            assert body["total"] == body["promises_broken"] == body["wishes_waiting"] == 1
        elif source == "main":
            assert response.status == 500 and "stages" not in body
        else:
            assert response.status == 503 and body.get("code") == "unavailable"
            assert "stages" not in body and "total" not in body
        assert PRIVATE not in str(body) + caplog.text and "Traceback" not in caplog.text
        if source in ("wishes", "both", "malformed"):
            assert "pipeline: желания не посчитать" in caplog.text
        if source in ("promises", "both"):
            assert "pipeline: нарушенные обещания не посчитать" in caplog.text
        if source == "bot":
            assert "pipeline: «закрыл бот» не посчитать" in caplog.text
        if source == "main":
            assert "uch_crm_pipeline: unavailable" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("module,method,helper", [
    (crm_promises, "count_wish_waiting", crm_engine._count_wishes),
    (crm_promises, "count_broken", crm_engine._count_promises_broken),
    (crm_bot_attribution, "report", crm_engine._won_by_bot),
])
async def test_cancelled_source_does_not_become_empty(module, method, helper, monkeypatch, caplog):
    async def cancel(*args):
        raise asyncio.CancelledError()
    monkeypatch.setattr(module, method, cancel)
    with pytest.raises(asyncio.CancelledError):
        await helper(None, OWNER)
    assert not caplog.records
