"""A lost Bot API response must not replay a claimed publication."""
import asyncio
import json

import asyncpg
import pytest

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401


class Response:
    def __init__(self, status, body):
        self.status, self.body = status, body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def json(self, **kwargs):
        if isinstance(self.body, Exception):
            raise self.body
        return self.body


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["listing", "event"])
@pytest.mark.parametrize("fault", ["timeout", "http_503"])
async def test_lost_transport_receipt_keeps_real_publication_claim(
        migrated_local_dsn, monkeypatch, target, fault):  # noqa: F811
    from services import bot_api, community_builder as cb, op_worker
    monkeypatch.setattr(bot_api, "_BASE_BACKOFF", 0)
    attempts, progress = [], []

    class SyntheticSession:
        def post(self, url, **_kwargs):
            attempts.append(url.rsplit("/", 1)[-1])
            if len(attempts) == 1:
                if fault == "timeout":
                    return Response(200, asyncio.TimeoutError())
                return Response(503, {"ok": False, "error_code": 503, "description": "synthetic"})
            return Response(200, {"ok": True, "result": {"message_id": 807}})

        async def close(self):
            return None

    async def transport():
        session = SyntheticSession()
        return session, cb.BotApiTelegram(session, "1:synthetic-never-used")

    async def thread(*_args):
        return True, 73

    async def noop(*_args):
        return None

    async def advance(n):
        progress.append(n)

    async def not_cancelled():
        return False

    monkeypatch.setattr(cb, "_publish_thread", thread)
    monkeypatch.setattr(op_worker, "_community_tg", transport)
    monkeypatch.setattr(op_worker, "_community_hooks", lambda *_: cb.Hooks(
        is_cancelled=not_cancelled, progress=advance, declare_total=noop, pause=noop))

    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        owner = 984714
        cid = await pool.fetchval(
            "INSERT INTO cb_communities(owner_id,tg_chat_id) VALUES($1,-701) RETURNING id", owner)
        if target == "listing":
            obj_id = await pool.fetchval(
                "INSERT INTO cb_listings(community_id,kind,title,status) VALUES($1,'offer','Test','approved') RETURNING id",
                cid)
            method, table = "sendMessage", "cb_listings"
        else:
            obj_id = await pool.fetchval(
                """INSERT INTO cb_events(community_id,kind,title,status,options)
                   VALUES($1,'poll','Test','draft','["Yes", "No"]'::jsonb) RETURNING id""", cid)
            method, table = "sendPoll", "cb_events"
        params = {"target": target, "id": obj_id, "community_id": cid}

        async def invoke():
            qid = await pool.fetchval(
                """INSERT INTO operation_queue(owner_id,op_type,status,params)
                   VALUES ($1,'community_publish','pending',$2::jsonb) RETURNING id""",
                owner, json.dumps(params))
            return await op_worker._exec_community_publish(pool, None, qid, owner, params)

        result = await invoke()
        assert attempts == [method], (attempts, result)
        assert result["status"] == "partial" and result["ok"] == 0 and result["community_publication_unconfirmed"]
        assert progress == []
        assert tuple(await pool.fetchrow(f"SELECT status,tg_message_id FROM {table} WHERE id=$1", obj_id)) == (
            "published", None)
        retry = await invoke()
        assert retry["status"] == "partial" and retry["ok"] == 0
        assert attempts == [method] and progress == []
