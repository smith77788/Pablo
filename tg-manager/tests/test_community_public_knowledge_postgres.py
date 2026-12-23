"""Official public metadata remains owner-selected, bounded and review-only."""
from tests.test_community_builder_deploy_postgres import _run, community, pool  # noqa: F401
from services import community_public_knowledge as public


def test_catalog_and_links():
    assert public.selected(["aiogram", "aiogram", "unknown", {}, "bot_api"]) == ["aiogram", "bot_api"]
    assert public.selected("aiogram") == []
    items = [
        {"title":"Release 1", "link":"https://github.com/aiogram/aiogram/releases/tag/v1", "published":"2026-01-01"},
        {"title":"External", "link":"https://example.invalid/releases/tag/v1"},
        {"title":"Other repo", "link":"https://github.com/other/repo/releases/tag/v1"},
        {"title":"No tag", "link":"https://github.com/aiogram/aiogram/releases/tag/"},
    ]
    c = public.candidates("aiogram", items)
    assert len(c) == 1
    assert c[0][1]["sources"][0]["published"] == "2026-01-01"
    assert c[0][1]["contributors"] == []
    assert c[0][1]["origin"] == "public_feed"


def test_opt_in_and_review_no_automatic_article(pool, community, monkeypatch):
    from services import community_agents as agents, community_ai as ai
    cid = community["id"]
    calls = []
    async def fake(key):
        calls.append(key)
        return [{"title":"Release test", "link":"https://github.com/aiogram/aiogram/releases/tag/v-test"}]
    monkeypatch.setattr(public, "fetch", fake)
    assert _run(public.collect(pool, community)) == 0 and not calls
    settings = ai.clean_settings({"knowledge_feeds":["aiogram", "unknown"]}, {})
    _run(ai.save_settings(pool, cid, settings))
    assert _run(public.collect(pool, community)) == 1
    assert _run(public.collect(pool, community)) == 0
    assert calls == ["aiogram"]
    actions = _run(agents.list_actions(pool, cid, agent="knowledge_curator"))["items"]
    assert len(actions) == 1 and actions[0]["status"] == "proposed"
    assert actions[0]["kind"] not in agents.SAFE_AUTO
    assert _run(pool.fetchval("SELECT count(*) FROM cb_kb_articles WHERE community_id=$1", cid)) == 0
    assert _run(agents.apply_action(pool, community, actions[0]["id"], knowledge_only=True))["status"] == "applied"
    assert _run(pool.fetchval("SELECT source FROM cb_kb_articles WHERE community_id=$1", cid)) == "public_feed"
    from services import community_brain as brain
    found = _run(brain.search(pool, community, "aiogram Release", include_messages=False))
    assert found[0]["link"] == "https://github.com/aiogram/aiogram/releases/tag/v-test"


def test_revocation_during_fetch_no_proposal(pool, community, monkeypatch):
    from services import community_ai as ai
    cid = community["id"]
    _run(ai.save_settings(pool, cid, ai.clean_settings({"knowledge_feeds":["aiogram"]}, {})))
    async def fake(key):
        await ai.save_settings(pool, cid, ai.clean_settings({"knowledge_feeds":[]}, {}))
        return [{"title":"Release test", "link":"https://github.com/aiogram/aiogram/releases/tag/v-test"}]
    monkeypatch.setattr(public, "fetch", fake)
    assert _run(public.collect(pool, community)) == 0
    assert _run(pool.fetchval("SELECT count(*) FROM cb_agent_actions WHERE community_id=$1 AND kind='kb_candidate'", cid)) == 0
    assert _run(public.status(pool, cid))["aiogram"]["last_result"] == "Источник выключен"


def test_source_failure_is_reported_without_retry_or_raw_error(pool, community, monkeypatch):
    from services import community_ai as ai
    cid = community["id"]
    _run(ai.save_settings(pool, cid, ai.clean_settings({"knowledge_feeds":["aiogram"]}, {})))
    calls = []
    async def fail(key):
        calls.append(key)
        raise RuntimeError("private diagnostic")
    monkeypatch.setattr(public, "fetch", fail)
    assert _run(public.collect(pool, community)) == 0
    assert _run(public.collect(pool, community)) == 0
    assert calls == ["aiogram"]
    assert _run(public.status(pool, cid))["aiogram"]["last_result"] == "Не удалось прочитать источник"


def test_public_opt_in_does_not_start_model_curator(pool, community, monkeypatch):
    from services import community_agents as agents, community_ai as ai, community_society as soc, ai_gateway
    cid = community["id"]
    _run(pool.execute("UPDATE cb_communities SET status='deployed' WHERE id=$1", cid))
    _run(ai.save_settings(pool, cid, ai.clean_settings({"knowledge_feeds":["aiogram"]}, {})))
    for title in ("Памятка по редактуре", "Памятка по редактуре 2"):
        _run(soc.kb_save(pool, cid, {"title":title, "body":"Общая памятка о проверке документации для редактора."}))
    models, reads = [], []
    async def fake_model(*a, **k):
        models.append(1)
        return "{}"
    async def fake_source(key):
        reads.append(key)
        return [{"title":"Synthetic release", "link":"https://github.com/aiogram/aiogram/releases/tag/v-test"}]
    monkeypatch.setattr(ai_gateway, "complete", fake_model)
    monkeypatch.setattr(public, "fetch", fake_source)
    _run(agents.tick(pool))
    assert reads == ["aiogram"]
    assert models == []
    assert not _run(pool.fetchval("SELECT 1 FROM cb_agents WHERE community_id=$1 AND agent_key='knowledge_curator'", cid))
    assert _run(pool.fetchval("SELECT count(*) FROM cb_agent_actions WHERE community_id=$1 AND kind='kb_candidate'", cid)) == 1


def test_content_plan_cannot_restore_revoked_source(pool, community, monkeypatch):
    from services import community_ai as ai, community_builder as cb, ai_gateway
    cid = community["id"]
    _run(ai.save_settings(pool, cid, ai.clean_settings({"knowledge_feeds":["aiogram"]}, {})))
    before = _run(cb.get_community(pool, community["owner_id"], cid))
    async def fake(*a, **k):
        await ai.patch_settings(pool, cid, community["owner_id"], {"knowledge_feeds":[]})
        return '["Тема один", "Тема два"]'
    monkeypatch.setattr(ai_gateway, "complete", fake)
    plan = _run(ai.content_plan(pool, before, {}, days=2))
    assert plan
    fresh = _run(cb.get_community(pool, community["owner_id"], cid))
    settings = ai.merge_settings(fresh["ai_settings"])
    assert settings["knowledge_feeds"] == []
    assert settings["content_plan"] == plan


def test_public_reference_must_use_unambiguous_release_tag():
    assert public.valid_release_link("aiogram", "https://github.com/aiogram/aiogram/releases/tag/v3.1.0")
    assert not public.valid_release_link("aiogram", "https://github.com/aiogram/aiogram/releases/tag/a/b")
    assert not public.valid_release_link("aiogram", "https://github.com/aiogram/aiogram/releases/tag/")
