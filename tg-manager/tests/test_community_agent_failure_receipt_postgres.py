"""An unsuccessful agent pass cannot apply proposals or expose exception payloads."""
import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from services import community_agents as agents, community_ai as ai, mini_app_api
from services import mini_app_community_builder as routes
from services.mini_app_auth import make_token
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401

PRIVATE = "SYNTHETIC_PRIVATE_AGENT_TOKEN"
OWNER = 92301


async def seed(pool):
    cid = await pool.fetchval("INSERT INTO cb_communities(owner_id,tg_chat_id) VALUES($1,$2) RETURNING id", OWNER, -92301)
    return {"id": cid, "owner_id": OWNER, "tg_chat_id": -92301}


@pytest.mark.asyncio
async def test_failed_runner_keeps_prior_and_partial_proposals_pending(migrated_local_dsn, monkeypatch, caplog):
    calls = []

    async def draft(*args, **kwargs):
        calls.append("draft")
        return {"id": 11}

    monkeypatch.setattr(ai, "generate_draft", draft)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        com = await seed(pool)
        cid = com["id"]
        await agents.configure(pool, cid, "chief_editor", {"autonomy": "auto", "enabled": True})
        prior = await agents.propose(pool, cid, "chief_editor", "draft", "Проверочный старый черновик")

        async def runner(p, c):
            await agents.propose(p, c["id"], "chief_editor", "draft", "Проверочный частичный черновик")
            raise RuntimeError(PRIVATE)

        monkeypatch.setitem(agents.RUNNERS, "chief_editor", runner)
        secret = "100000:synthetic-agent-failure"
        monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
        def signed(uid):
            return {"Authorization": "Bearer " + make_token(uid, secret, sid="agent-failure")}
        app = web.Application()
        routes.setup_routes(app, pool)
        path = f"/api/miniapp/cb/community/{cid}/agent/chief_editor/run"
        async with TestClient(TestServer(app)) as client:
            assert (await client.post(path)).status == 401
            assert (await client.post(path, headers=signed(OWNER+1))).status == 404
            response = await client.post(path, headers=signed(OWNER))
            assert response.status == 200
            result = await response.json()
        rows = await pool.fetch("SELECT id,status FROM cb_agent_actions WHERE community_id=$1 ORDER BY id", cid)
        receipt = await pool.fetchrow("SELECT last_result,last_run_at FROM cb_agents WHERE community_id=$1 AND agent_key='chief_editor'", cid)
        assert [r["status"] for r in rows] == ["proposed", "proposed"]
        assert rows[0]["id"] == prior and not calls
        assert result["new"] is None and result["auto_applied"] == 0 and result["ok"] is False
        assert receipt["last_result"] == result["result"] and receipt["last_run_at"]
        assert "авто" in result["result"] and PRIVATE not in str(result) + caplog.text

        # A later completed run follows the original configured internal draft policy.
        async def success(*args):
            return 0
        monkeypatch.setitem(agents.RUNNERS, "chief_editor", success)
        result = await agents.run_agent(pool, com, "chief_editor")
        assert result["new"] == 0 and result["auto_applied"] == 2
        assert calls == ["draft", "draft"]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["exception", "private_error", "known_privacy"])
async def test_action_failed_receipt_never_persists_raw_error(migrated_local_dsn, monkeypatch, caplog, case):
    privacy = "ИИ не ответил: локальная модель недоступна или не дала ответ; внешняя передача запрещена"
    attempts = []

    async def draft(*args, **kwargs):
        attempts.append("draft")
        if case == "exception":
            raise RuntimeError(PRIVATE)
        return {"error": privacy if case == "known_privacy" else PRIVATE}

    monkeypatch.setattr(ai, "generate_draft", draft)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        com = await seed(pool)
        cid = com["id"]
        aid = await agents.propose(pool, cid, "chief_editor", "draft", "Черновик", payload={"topic": "Проверка"})
        assert await agents.apply_action(pool, {**com,"id":cid+100}, aid) is None
        result = await agents.apply_action(pool, com, aid)
        row = await pool.fetchrow("SELECT status,result,payload FROM cb_agent_actions WHERE id=$1", aid)
        assert row["status"] == result["status"] == "failed"
        assert row["result"] == result["result"]
        assert PRIVATE not in str(result) + str(row["result"]) + caplog.text
        if case == "known_privacy":
            assert result["result"] == privacy
        else:
            assert "перед повтором" in result["result"]
        assert await agents.apply_action(pool, com, aid) is None
        assert attempts == ["draft"]
