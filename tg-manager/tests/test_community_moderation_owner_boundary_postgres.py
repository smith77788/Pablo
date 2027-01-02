"""Shared-chat records must not authorize reading or writing another owner's guard."""
import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import community_builder as cb, chat_guard as cg, mini_app_api as M, mini_app_community_builder as routes
from services.mini_app_auth import make_token
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401

A, B, CHAT = 977201, 977202, -1009772010001
SECRET = "100000:synthetic-moderation-scope"


def signed(uid):
    return {"Authorization": "Bearer " + make_token(uid, SECRET, sid="moderation-owner")}


def path(com):
    return f"/api/miniapp/cb/community/{com['id']}/moderation"


async def seed(pg):
    a = await cb.create_community(pg, A, CHAT, "infragram_society",
                                  chat_info={"username": "owner_topic_fixture"})
    b = await cb.create_community(pg, B, CHAT, "infragram_society",
                                  chat_info={"username": "foreign_topic_fixture"})
    for com, thread in [(a, 71), (b, 92)]:
        await pg.execute("INSERT INTO cb_deploy_items(community_id,item_key,kind,tg_thread_id,status) "
                         "VALUES($1,'topic:hq','topic',$2,'done')", com["id"], thread)
    await pg.execute("UPDATE cb_communities SET updated_at=now()+interval '1 day' WHERE id=$1", b["id"])
    await cg.register_chat(pg, A, CHAT, "OWNER PRIVATE GUARD")
    await cg.set_setting(pg, CHAT, "welcome_text", "OWNER_CONFIDENTIAL")
    await cg.set_setting(pg, CHAT, "clean_other", False)
    await cg.add_warning(pg, CHAT, 977299)
    return a, b


def welcome(text):
    return {"enabled": True, "text": text, "steps": [],
            "buttons": [{"text": "Rules", "target": "section:hq"}], "ttl": 60}


@pytest.mark.asyncio
async def test_welcome_buttons_resolve_only_exact_owned_community(migrated_local_dsn, monkeypatch):
    monkeypatch.setattr(M, "_bot_token", lambda: SECRET)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pg:
        a, b = await seed(pg)
        app = web.Application()
        routes.setup_routes(app, pg)
        async with TestClient(TestServer(app)) as client:
            # A fresh successful save must still resolve A even though B was newer.
            resp = await client.post(path(a), headers=signed(A), json={"welcome": welcome("Hello safe")})
            assert resp.status == 200
            saved = await cg.get_chat(pg, CHAT)
            assert saved["owner_id"] == A
            assert saved["settings"]["welcome_buttons"] == [{"text":"Rules", "url":"https://t.me/owner_topic_fixture/71"}]
            assert "foreign_topic_fixture" not in str(saved)
            assert saved["settings"]["clean_other"] is False
            assert (await client.get(path(a), headers=signed(B))).status == 404


@pytest.mark.asyncio
async def test_foreign_guard_read_and_write_denied_without_mutation(migrated_local_dsn, monkeypatch):
    monkeypatch.setattr(M, "_bot_token", lambda: SECRET)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pg:
        a, b = await seed(pg)
        before = dict(await pg.fetchrow("SELECT * FROM guard_chats WHERE chat_id=$1", CHAT))
        cfg_before = dict(await pg.fetchrow("SELECT * FROM cb_communities WHERE id=$1", b["id"]))
        app = web.Application()
        routes.setup_routes(app, pg)
        async with TestClient(TestServer(app)) as client:
            good = await client.get(path(a), headers=signed(A))
            assert good.status == 200
            assert "OWNER_CONFIDENTIAL" in await good.text()
            bad = await client.get(path(b), headers=signed(B))
            assert bad.status == 403
            assert "OWNER_CONFIDENTIAL" not in await bad.text()
            assert "977299" not in await bad.text()
            bad = await client.post(path(b), headers=signed(B), json={"welcome":welcome("Foreign edit")})
            assert bad.status == 403
            assert "OWNER_CONFIDENTIAL" not in await bad.text()
        assert dict(await pg.fetchrow("SELECT * FROM guard_chats WHERE chat_id=$1", CHAT)) == before
        assert dict(await pg.fetchrow("SELECT * FROM cb_communities WHERE id=$1", b["id"])) == cfg_before


@pytest.mark.asyncio
async def test_competing_owner_claim_does_not_modify_loser_config(migrated_local_dsn):
    import asyncio
    async with asyncpg.create_pool(migrated_local_dsn, min_size=2, max_size=5) as pg:
        a, b = await seed(pg)
        await pg.execute("DELETE FROM guard_chats WHERE chat_id=$1", CHAT)
        await pg.execute("DELETE FROM guard_warnings WHERE chat_id=$1", CHAT)
        before = {com["id"]: dict(await pg.fetchrow("SELECT * FROM cb_communities WHERE id=$1", com["id"]))
                  for com in (a,b)}
        async def attempt(com):
            cfg = {**com["config"], "welcome": welcome("Own winner")}
            return await cb.save_and_apply_moderation(pg, com["owner_id"], com["id"], CHAT, cfg)
        result = await asyncio.gather(attempt(a), attempt(b), return_exceptions=True)
        assert sum(isinstance(x, cb.ModerationScopeDenied) for x in result) == 1
        assert sum(isinstance(x, dict) for x in result) == 1
        guard = await cg.get_chat(pg, CHAT)
        winner, loser = (a,b) if guard["owner_id"] == A else (b,a)
        assert guard["settings"]["welcome_buttons"][0]["url"] == (
            "https://t.me/owner_topic_fixture/71" if winner is a else "https://t.me/foreign_topic_fixture/92")
        assert dict(await pg.fetchrow("SELECT * FROM cb_communities WHERE id=$1", loser["id"])) == before[loser["id"]]
        # No existing guard belonging to an unrelated owner may be mutated
        # by a mismatched community, a mismatched chat, or an archived record.
        before_guard = dict(await pg.fetchrow("SELECT * FROM guard_chats WHERE chat_id=$1", CHAT))
        with pytest.raises(cb.ModerationScopeDenied):
            await cb.apply_moderation(pg, winner["owner_id"], CHAT, winner["config"], community_id=loser["id"])
        with pytest.raises(cb.ModerationScopeDenied):
            await cb.apply_moderation(pg, winner["owner_id"], CHAT-1, winner["config"], community_id=winner["id"])
        await cb.archive_community(pg, winner["owner_id"], winner["id"])
        with pytest.raises(cb.ModerationScopeDenied):
            await cb.apply_moderation(pg, winner["owner_id"], CHAT, winner["config"], community_id=winner["id"])
        assert dict(await pg.fetchrow("SELECT * FROM guard_chats WHERE chat_id=$1", CHAT)) == before_guard
        assert await pg.fetchval("SELECT COUNT(*) FROM guard_chats") == 1


@pytest.mark.asyncio
async def test_storage_failure_rolls_back_config_and_guard(migrated_local_dsn):
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pg:
        a, _ = await seed(pg)
        before = dict(await pg.fetchrow("SELECT * FROM cb_communities WHERE id=$1", a["id"]))
        guard = dict(await pg.fetchrow("SELECT * FROM guard_chats WHERE chat_id=$1", CHAT))
        await pg.execute("""CREATE FUNCTION fail_guard_update() RETURNS trigger LANGUAGE plpgsql AS $$
                             BEGIN RAISE EXCEPTION 'synthetic guard storage failure'; END; $$;
                             CREATE TRIGGER fail_guard_update BEFORE UPDATE ON guard_chats
                             FOR EACH ROW EXECUTE FUNCTION fail_guard_update();""")
        cfg = {**a["config"], "welcome": welcome("Must not persist")}
        with pytest.raises(asyncpg.PostgresError):
            await cb.save_and_apply_moderation(pg, A, a["id"], CHAT, cfg)
        assert dict(await pg.fetchrow("SELECT * FROM cb_communities WHERE id=$1", a["id"])) == before
        assert dict(await pg.fetchrow("SELECT * FROM guard_chats WHERE chat_id=$1", CHAT)) == guard


def test_moderation_denial_and_unknown_provider_diagnostics_are_safe():
    assert cb.describe_tg_error(cb.ModerationScopeDenied().description) == "Настройки охраны недоступны для этого сообщества"
    assert cb.describe_tg_error("not enough rights") == "у бота нет нужного права администратора в группе"
    raw = "unrecognized synthetic private URL https://example.invalid/private-fixture"
    assert raw not in cb.describe_tg_error(raw)
    assert "private-fixture" not in cb.describe_tg_error(raw)
