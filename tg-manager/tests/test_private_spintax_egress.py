"""Arbitrary text cannot be classified as public by its caller."""
from unittest.mock import AsyncMock, Mock

import pytest

from services import ai_claude, ai_providers, channel_admin as ca, spintax_ai


@pytest.mark.asyncio
@pytest.mark.parametrize("system,user",[("synthetic secret","plain"), ("plain","synthetic private message"), ("","")])
async def test_never_discover_or_call_providers(monkeypatch, system, user):
    enabled = Mock(return_value=True)
    complete = AsyncMock(return_value="would have been sent")
    monkeypatch.setattr(ai_claude, "enabled", enabled)
    monkeypatch.setattr(ai_claude, "complete", complete)
    discover = Mock(side_effect=AssertionError("provider discovery forbidden"))
    monkeypatch.setattr(ai_providers, "configured_providers", discover)
    with pytest.raises(spintax_ai.SpintaxServiceError, match="Конфиденциальность"):
        await spintax_ai.complete(system,user)
    discover.assert_not_called()
    enabled.assert_not_called()
    complete.assert_not_awaited()


@pytest.mark.asyncio
async def test_setup_privacy_refusal_cannot_become_fallback_setup(monkeypatch):
    pool = AsyncMock()
    monkeypatch.setattr(ca, "get_admin", AsyncMock(return_value={"topic":"synthetic private topic"}))
    monkeypatch.setattr(ca, "channel_row", AsyncMock(return_value={"title":"synthetic private title"}))
    snap = {"title":"synthetic private title", "recent":[{"text":"synthetic private history"}]}
    async def refusal(system,user):
        raise spintax_ai.AiPrivacyBlocked()
    ensure_plan = AsyncMock()
    monkeypatch.setattr(ca, "ensure_plan", ensure_plan)
    with pytest.raises(ca.AiPrivacyBlocked, match="Конфиденциальность"):
        await ca.setup_channel(pool,1,2,complete=refusal,snap=snap)
    pool.execute.assert_not_awaited()
    ensure_plan.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("claude_enabled",[False,True])
async def test_no_sdk_constructor_or_fallback_even_if_configured(monkeypatch,claude_enabled):
    import openai
    enabled = Mock(return_value=claude_enabled)
    monkeypatch.setattr(ai_claude,"enabled",enabled)
    client = Mock(side_effect=AssertionError("SDK activation forbidden"))
    monkeypatch.setattr(openai,"AsyncOpenAI",client)
    with pytest.raises(spintax_ai.AiPrivacyBlocked):
        await spintax_ai.complete("synthetic confidential title","private text")
    enabled.assert_not_called()
    client.assert_not_called()


@pytest.mark.asyncio
async def test_blocked_prewrite_does_not_consume_attempt(monkeypatch):
    from services import channel_brain as cb
    pool = AsyncMock()
    pool.fetch.return_value = [{"id":7,"pillar":"synthetic","topic":""}]
    monkeypatch.setattr(ca,"get_admin",AsyncMock(return_value={"topic":"synthetic"}))
    monkeypatch.setattr(ca,"channel_row",AsyncMock(return_value={"title":"synthetic"}))
    monkeypatch.setattr(ca,"_post_context",AsyncMock(return_value={
        "news_mode":False,"is_intro":False,"rules":cb.BrandRules(),"pillar":"synthetic",
        "profile":{"topic":"synthetic"},"recent":[],"best":[],"lessons":[]}))
    with pytest.raises(ca.AiPrivacyBlocked):
        await ca.prewrite(pool,1,2)
    pool.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_semantic_duplicate_check_is_not_false_success(monkeypatch):
    pool = AsyncMock()
    pool.fetch.return_value = [{"body":"synthetic earlier message"}]
    with pytest.raises(ca.AiPrivacyBlocked):
        await ca.is_duplicate_of_recent(pool,1,2,"synthetic newer message")
    pool.execute.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("manual",[False,True])
async def test_post_privacy_refusal_preserves_slot_and_failure_streak(monkeypatch,manual):
    from datetime import datetime, timezone
    pool = AsyncMock()
    pool.fetchval.return_value = 0
    pool.fetchrow.return_value = {"id":7,"pillar":"synthetic","topic":"","body":None}
    err = ca.AiPrivacyBlocked("Конфиденциальность: внешний ИИ отключен")
    monkeypatch.setattr(ca,"channel_row",AsyncMock(return_value={"title":"synthetic"}))
    monkeypatch.setattr(ca,"_prewritten_draft",AsyncMock(return_value=None))
    monkeypatch.setattr(ca,"write_post",AsyncMock(side_effect=err))
    fail = AsyncMock()
    monkeypatch.setattr(ca,"_fail",fail)
    monkeypatch.setattr(ca,"log_event",AsyncMock())
    admin = {"owner_id":1,"channel_id":2,"publish_mode":"auto","posts_per_day":1,
             "window_start":0,"window_end":24,"tz_offset":0,"fail_streak":2}
    if manual:
        with pytest.raises(ca.AiPrivacyBlocked):
            await ca.tick_post(pool,None,admin,now=datetime.now(timezone.utc),manual=True)
    else:
        assert await ca.tick_post(pool,None,admin,now=datetime.now(timezone.utc)) == "privacy_blocked"
        query,*args = pool.execute.await_args.args
        assert "last_error" in query and "fail_streak" not in query
        assert args[:3] == [1,2,str(err)]
    assert all("status='done'" not in c.args[0] for c in pool.execute.await_args_list)
    fail.assert_not_awaited()


@pytest.mark.asyncio
async def test_runner_setup_privacy_is_not_failure(monkeypatch):
    from services import channel_admin_runner as runner, va_references
    pool = AsyncMock()
    admin = {"id":9,"owner_id":1,"channel_id":2,"fail_streak":1}
    err = ca.AiPrivacyBlocked("Конфиденциальность: внешний ИИ отключен")
    async def rows(pool,where,*args):
        return [admin] if where.startswith("NOT setup_done") else []
    monkeypatch.setattr(runner,"_rows",rows)
    monkeypatch.setattr(ca,"setup_channel",AsyncMock(side_effect=err))
    fail = AsyncMock()
    monkeypatch.setattr(ca,"_fail",fail)
    monkeypatch.setattr(ca,"log_event",AsyncMock())
    monkeypatch.setattr(runner,"_scan_live_news",AsyncMock(return_value={"scanned":0,"drafts":0}))
    monkeypatch.setattr(runner,"_prewrite_pass",AsyncMock(return_value=0))
    monkeypatch.setattr(runner,"_daily_reports",AsyncMock(return_value=0))
    monkeypatch.setattr(va_references,"refresh_due",AsyncMock(return_value=0))
    result = await runner.run_once(pool,None)
    assert result["setup"] == 0 and result["posted"] == 0
    updates = [c.args for c in pool.execute.await_args_list if "last_error" in c.args[0]]
    assert len(updates) == 1 and updates[0][1:] == (1,2,str(err),None)
    assert "fail_streak" not in updates[0][0]
    fail.assert_not_awaited()


@pytest.mark.asyncio
async def test_runner_news_privacy_restores_pending_with_no_claimed_success(monkeypatch):
    from services import channel_admin_runner as runner
    pool = AsyncMock()
    pool.fetchval.return_value = 0
    pool.fetch.return_value = [{"id":7}]
    err = ca.AiPrivacyBlocked("Конфиденциальность: внешний ИИ отключен")
    monkeypatch.setattr(ca,"write_post",AsyncMock(side_effect=err))
    monkeypatch.setattr(ca,"log_event",AsyncMock())
    admin={"owner_id":1,"channel_id":2,"posts_per_day":1}
    assert not await runner._draft_live_news(pool,None,admin)
    calls = [c.args for c in pool.execute.await_args_list]
    assert "status='pending'" in calls[0][0] and "attempts-1" in calls[0][0]
    assert calls[0][1:] == ([7],1,2)
    assert "last_error" in calls[1][0] and "fail_streak" not in calls[1][0]


@pytest.mark.asyncio
async def test_signed_miniapp_request_refused_before_external_model(monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from services import mini_app_api, mini_app_content
    from services.mini_app_auth import make_token
    token="1:synthetic-spintax-privacy"
    monkeypatch.setattr(mini_app_api,"_bot_token",lambda:token)
    model = AsyncMock(side_effect=AssertionError("external model forbidden"))
    monkeypatch.setattr(ai_claude,"complete",model)
    app=web.Application()
    mini_app_content.setup_routes(app,None)
    path="/api/miniapp/spintax/generate"
    auth={"Authorization":"Bearer "+make_token(123,token)}
    private="synthetic private message"
    async with TestClient(TestServer(app)) as client:
        assert (await client.post(path,json={"script":private})).status == 401
        result=await client.post(path,headers=auth,json={"script":private})
        assert result.status == 400
        payload=await result.text()
        assert "Конфиденциальность" in payload and private not in payload
    model.assert_not_awaited()
