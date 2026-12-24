"""Owner scope, explicit preview confirmation, concurrent dedup. No provider calls."""
import asyncio
import pytest
from tests.test_community_builder_deploy_postgres import _run, community, pool
from services import community_source_catalog as catalog


def test_nomination_scope_confirmation_and_concurrent_repeat(pool, community):
    uid, cid = community["owner_id"], community["id"]
    paste = "https://example.com/ — Медиа\nhttps://t.me/example_channel — Канал"
    token = catalog.review(paste)["fingerprint"]
    with pytest.raises(PermissionError):
        _run(catalog.nominate(pool, uid+1, cid, paste, token))
    with pytest.raises(ValueError, match="Список изменился"):
        _run(catalog.nominate(pool, uid, cid, paste + "\nhttps://example.org/", token))
    assert _run(catalog.list_catalog(pool, uid, cid)) == []
    async def concurrent():
        return await asyncio.gather(*(catalog.nominate(pool,uid,cid,paste,token) for _ in range(2)))
    results = _run(concurrent())
    assert sorted(x["added"] for x in results) == [0, 2]
    records = _run(catalog.list_catalog(pool,uid,cid))
    assert len(records) == 2 and all(not r["studied"] and r["status"] == "nominated" for r in records)
    assert _run(catalog.list_catalog(pool,uid+1,cid)) == []
    assert _run(pool.fetchval("SELECT count(*) FROM cb_agent_actions WHERE community_id=$1 AND agent_key='knowledge_curator' AND kind='note'",cid)) ==2
    assert _run(pool.fetchval("SELECT count(*) FROM cb_kb_articles WHERE community_id=$1",cid)) ==0


def test_nomination_atomic_failure(pool, community, monkeypatch):
    from services import community_agents
    uid, cid = community["owner_id"], community["id"]
    paste = "https://example.com/\nhttps://example.org/"
    token = catalog.review(paste)["fingerprint"]
    original = community_agents.propose
    calls = []
    async def fail(*args, **kw):
        calls.append(1)
        if len(calls)==2:
            raise RuntimeError("synthetic failure")
        return await original(*args, **kw)
    monkeypatch.setattr(community_agents,"propose",fail)
    with pytest.raises(RuntimeError, match="synthetic failure"):
        _run(catalog.nominate(pool,uid,cid,paste,token))
    assert _run(catalog.list_catalog(pool,uid,cid)) == []
