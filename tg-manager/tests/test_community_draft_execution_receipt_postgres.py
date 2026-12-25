"""Only the linked operation can claim a draft with a durable admission receipt."""
import asyncio
import json

import asyncpg
import pytest

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize("source", (
    "different-op", "legacy-alias", "legacy-unlinked", "simultaneous",
    "reserved", "zero-receipt", "negative-receipt", "unconfirmed-replay", "withdrawn", "missing",
))
async def test_worker_draft_claim_matches_reviewed_operation(monkeypatch, migrated_local_dsn, source):  # noqa: F811
    from services import community_builder, op_status, op_worker

    async def noop(*args, **kwargs):
        return None

    async def not_cancelled():
        return False

    async def thread(*args):
        return True, 73

    calls = []

    class SyntheticTransport:
        async def call(self, method, **kwargs):
            calls.append((method, kwargs["chat_id"]))
            if source == "unconfirmed-replay":
                raise asyncio.CancelledError
            return {"message_id": 701}

    class Session:
        close = staticmethod(noop)

    async def synthetic_transport():
        return Session(), SyntheticTransport()

    monkeypatch.setattr(community_builder, "_publish_thread", thread)
    monkeypatch.setattr(op_worker, "_community_tg", synthetic_transport)
    monkeypatch.setattr(op_worker, "_community_hooks", lambda *_: community_builder.Hooks(
        is_cancelled=not_cancelled, progress=noop, declare_total=noop, pause=noop))

    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        owner = 987110
        cid = await pool.fetchval("INSERT INTO cb_communities(owner_id,tg_chat_id) VALUES($1,-731) RETURNING id", owner)
        did = await pool.fetchval("""INSERT INTO cb_ai_drafts(community_id,kind,body,status)
            VALUES($1,'fixture','Synthetic message','approved') RETURNING id""", cid)
        params = {"community_id": cid, "id": did, "target": "draft"}

        async def queue(payload):
            return await pool.fetchval("""INSERT INTO operation_queue(owner_id,op_type,status,params)
                VALUES($1,'community_publish','pending',$2::jsonb) RETURNING id""", owner, json.dumps(payload))

        legit = await queue(params)
        if source != "legacy-unlinked":
            await pool.execute("UPDATE cb_ai_drafts SET op_id=$2 WHERE id=$1", did, legit)
        if source in {"reserved", "zero-receipt", "negative-receipt", "unconfirmed-replay", "withdrawn", "missing"}:
            if source == "unconfirmed-replay":
                with pytest.raises(asyncio.CancelledError):
                    await op_worker._exec_community_publish(pool, None, legit, owner, params)
            elif source == "missing":
                await pool.execute("DELETE FROM cb_ai_drafts WHERE id=$1", did)
            else:
                receipt = {"zero-receipt": 0, "negative-receipt": -1}.get(source)
                await pool.execute("UPDATE cb_ai_drafts SET status=$2,tg_message_id=$3 WHERE id=$1",
                                   did, "rejected" if source == "withdrawn" else "published", receipt)
            prior = await pool.fetchrow("SELECT status,published_at,tg_message_id,op_id FROM cb_ai_drafts WHERE id=$1", did)
            result = await op_worker._exec_community_publish(pool, None, legit, owner, params)
            assert result["ok"] == 0 and result["skipped"] == 1
            assert op_status.classify_final(result["status"], result["ok"], done_items=0, total_items=1) == "partial"
            assert "message_id" not in result
            expected = "не выполнялась" if source in {"withdrawn", "missing"} else "не подтверждён"
            assert expected in result["summary"]
            assert calls == ([("sendRichMessage", -731)] if source == "unconfirmed-replay" else [])
            assert await pool.fetchrow("SELECT status,published_at,tg_message_id,op_id FROM cb_ai_drafts WHERE id=$1", did) == prior
            return
        if source == "simultaneous":
            wrong = await queue(params)
            refused, accepted = await asyncio.gather(
                op_worker._exec_community_publish(pool, None, wrong, owner, params),
                op_worker._exec_community_publish(pool, None, legit, owner, params),
            )
            assert refused["status"] == "partial" and refused["ok"] == 0
            assert accepted.get("message_id") == 701
            assert calls == [("sendRichMessage", -731)]
            return
        if source != "legacy-unlinked":
            older = {**params, "id": f"000{did}", "community_id": f"000{cid}"} if source == "legacy-alias" else params
            wrong = await queue(older)
            refused = await op_worker._exec_community_publish(pool, None, wrong, owner, older)
            assert refused.get("skipped") == 1
            assert op_status.classify_final(refused["status"], refused["ok"], done_items=0, total_items=1) == "partial"
            assert not calls
            row = await pool.fetchrow("SELECT status,published_at,tg_message_id,op_id FROM cb_ai_drafts WHERE id=$1", did)
            assert tuple(row) == ("approved", None, None, legit)

        denied = await op_worker._exec_community_publish(pool, None, legit, owner + 1, params)
        assert denied["status"] == "failed" and not calls
        accepted = await op_worker._exec_community_publish(pool, None, legit, owner, params)
        assert accepted.get("message_id") == 701
        duplicate = await op_worker._exec_community_publish(pool, None, legit, owner, params)
        assert duplicate.get("status") == "done" and duplicate.get("ok") == 0
        assert duplicate.get("skipped") == 1 and "message_id" not in duplicate
        if source in {"different-op", "legacy-alias"}:
            prior_for_other = await op_worker._exec_community_publish(pool, None, wrong, owner, params)
            assert prior_for_other["status"] == "partial" and "message_id" not in prior_for_other
        assert calls == [("sendRichMessage", -731)]
        assert await pool.fetchval("SELECT tg_message_id FROM cb_ai_drafts WHERE id=$1", did) == 701
