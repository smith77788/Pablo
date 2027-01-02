"""Жизненный цикл ресурса на настоящей базе: версии, факты, запросы, черновики, чужой владелец.

Telegram подменён. Нужен INFRAGRAM_TEST_DSN, как у других *_postgres.py.
"""
from __future__ import annotations

import asyncio
import os
import random
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import asyncpg
import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import account_manager as am
from services import op_worker
from services import resource_farm as rf
from services import resource_farm_ops as ops
from services import resource_farm_runner as runner
from services.resource_lifecycle import drafts, executor, profiles, store
from services.resource_lifecycle.store import LifecycleError

SECRET = "only-a-disposable-lifecycle-fixture"
# Пост фермы — до 50 символов (слово владельца 29.12.2026), и вместе с правкой « Удачи.» тоже.
TEXT = "Первый телескоп: начните с бинокля."


class NoDelay(random.Random):
    def uniform(self, a, b):
        return 0


@pytest_asyncio.fixture
async def pool():
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("needs test PostgreSQL")
    async with asyncpg.create_pool(dsn, min_size=1, max_size=6) as p:
        yield p


@pytest_asyncio.fixture
async def owner(pool):
    uid = 991_000_000_000_000 + uuid.uuid4().int % 10**12
    yield uid
    for sql in ("DELETE FROM farm_resources WHERE owner_id=$1", "DELETE FROM farm_create_jobs WHERE owner_id=$1",
                "DELETE FROM farm_profiles WHERE owner_id=$1", "DELETE FROM rl_facts WHERE owner_id=$1",
                "DELETE FROM rl_fact_events WHERE owner_id=$1", "DELETE FROM rl_revisions WHERE owner_id=$1",
                "DELETE FROM operation_queue WHERE owner_id=$1", "DELETE FROM rl_requests WHERE owner_id=$1",
                "DELETE FROM farm_orders WHERE owner_id=$1", "DELETE FROM managed_channels WHERE owner_id=$1",
                "DELETE FROM managed_bots WHERE added_by=$1", "DELETE FROM tg_accounts WHERE owner_id=$1"):
        await pool.execute(sql, uid)


async def _account(pool, owner, **cols):
    return await pool.fetchval(
        "INSERT INTO tg_accounts(owner_id,phone,session_str,is_active) VALUES($1,$2,'synthetic',$3) RETURNING id",
        owner, "+7999" + str(uuid.uuid4().int % 10**7).zfill(7), cols.get("active", True))


async def _resource(pool, owner, **cols):
    base = {"owner_id": owner, "kind": "channel", "status": "warming", "title": "Космос",
            "tg_id": uuid.uuid4().int % 10**12 + 1, "access_hash": 9, "alive_checked_at": store.now(), **cols}
    if "creator_acc_id" not in base:
        base["creator_acc_id"] = await _account(pool, owner)
    names, marks = ", ".join(base), ", ".join(f"${i + 1}" for i in range(len(base)))
    return await pool.fetchval(f"INSERT INTO farm_resources({names}) VALUES({marks}) RETURNING id", *base.values())


async def _profile(pool, owner, **extra):
    got = await rf.save_profile(pool, owner, {"name": "Космос", "topic": "космос", "ai_share": 0,
                                              "templates": ["раз"], **extra})
    assert got["ok"], got
    return int(got["profile"]["id"]), got["rev"]


def _telegram(monkeypatch, **replies):
    """Подменить Telegram и аренду аккаунтов; вернуть карту подмен."""
    async def accounts(_pool, _owner, ids, _action):
        return [{"id": i, "session_str": "synthetic"} for i in ids or []]

    monkeypatch.setattr(ops, "_accounts", accounts)
    for name, value in (("_is_cancelled", False), ("try_claim_account", True), ("release_accounts", None)):
        monkeypatch.setattr(op_worker, name, AsyncMock(return_value=value))
    monkeypatch.setattr(op_worker, "cancellable_pause", AsyncMock())
    monkeypatch.setattr(executor.asyncio, "sleep", AsyncMock())
    fakes = {name: AsyncMock(return_value=value) for name, value in {
        "set_channel_photo": "", "set_channel_username": "", "edit_channel_title": True, "edit_channel_about": True,
        "post_to_channel": {"msg_id": 55}, **{k: v for k, v in replies.items() if k != "card"}}.items()}
    for name, fake in fakes.items():
        monkeypatch.setattr(am, name, fake)
    card = {"outcome": "ok", "creator": True, "admin": False, "restricted": False, "title": "Космос", "about": "",
            "username": "", "avatar": False, "discussion": False, **replies.get("card", {})}
    fakes["card"] = AsyncMock(return_value=card)
    monkeypatch.setattr(ops.tg, "check_alive", fakes["card"])
    return fakes


async def _tend(pool, owner):
    op = await pool.fetchval(
        "INSERT INTO operation_queue(owner_id,op_type,status,params) VALUES($1,'farm_tend','running','{}') "
        "RETURNING id", owner)
    return await ops.exec_tend(pool, None, op, owner, {})


async def _fact(pool, owner, ref, field):
    return await pool.fetchrow("SELECT value, outcome, reason FROM rl_facts WHERE owner_id=$1 AND ref=$2 "
                               "AND field=$3", owner, ref, field)


# ── Версии ───────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_independent_edits_merge_and_a_real_conflict_is_returned(pool, owner):
    pid, rev = await _profile(pool, owner)
    assert (await rf.save_profile(pool, owner, {"id": pid, "topic": "звёзды", "base_rev": rev}))["rev"] == rev + 1
    second = await rf.save_profile(pool, owner, {"id": pid, "ai_share": 30, "base_rev": rev})
    assert second["ok"] and second["merged"]
    got = await rf.get_profile(pool, owner, pid)
    assert (got["topic"], got["ai_share"], got["templates"]) == ("звёзды", 30, ["раз"])
    clash = await rf.save_profile(pool, owner, {"id": pid, "topic": "рыбалка", "base_rev": rev})
    assert clash["status"] == 409 and clash["conflicts"][0]["label"] == "Тема"
    assert (await rf.get_profile(pool, owner, pid))["topic"] == "звёзды"


@pytest.mark.asyncio
async def test_simultaneous_saves_never_lose_one(pool, owner):
    pid, rev = await _profile(pool, owner)
    got = await asyncio.gather(*(rf.save_profile(pool, owner, {"id": pid, "base_rev": rev, **part}) for part in (
        {"topic": "звёзды"}, {"ai_share": 40}, {"language": "en"}, {"schedule_days": 3})))
    assert all(g["ok"] for g in got), got
    now = await rf.get_profile(pool, owner, pid)
    assert (now["topic"], now["ai_share"], now["language"], now["schedule_days"]) == ("звёзды", 40, "en", 3)
    assert sorted(g["rev"] for g in got) == [rev + 1, rev + 2, rev + 3, rev + 4]


@pytest.mark.asyncio
async def test_restoring_a_version_adds_a_new_one_and_keeps_the_replaced(pool, owner):
    pid, rev = await _profile(pool, owner)
    await rf.save_profile(pool, owner, {"id": pid, "topic": "рыбалка", "templates": ["два", "три"]})
    with pytest.raises(LifecycleError):
        await profiles.restore(pool, owner, pid, rev, rev)
    got = await profiles.restore(pool, owner, pid, rev, rev + 1)
    assert got == {"rev": rev + 2, "changed": True}
    now = await rf.get_profile(pool, owner, pid)
    assert (now["topic"], now["templates"]) == ("космос", ["раз"])
    past = (await profiles.timeline(pool, owner, pid))["revisions"]
    assert [p["rev"] for p in past] == [3, 2, 1] and "Восстановлена версия 1" in past[0]["note"]


@pytest.mark.asyncio
async def test_a_change_made_around_the_history_becomes_a_version(pool, owner):
    pid, rev = await _profile(pool, owner)
    await pool.execute("UPDATE farm_profiles SET topic='мимо' WHERE id=$1", pid)
    past = (await profiles.timeline(pool, owner, pid))["revisions"]
    assert past[0]["note"] == "Изменено вне истории" and past[0]["changes"][0]["after"] == "мимо"


@pytest.mark.asyncio
async def test_a_profile_is_replaced_not_lost(pool, owner):
    old, _ = await _profile(pool, owner)
    heir, _ = await _profile(pool, owner, name="Наследник", topic="рыбалка")
    rid = await _resource(pool, owner, profile_id=old)
    with pytest.raises(LifecycleError) as refused:
        await profiles.remove(pool, owner, old)
    assert refused.value.status == 409
    assert await profiles.remove(pool, owner, old, heir) == {"moved": 1}
    view = await store.passport_view(pool, owner, "farm", rid)
    assert next(c for c in view["config"] if c["field"] == "topic")["value"] == "рыбалка"
    assert "заменён на «Наследник»" in view["revisions"][0]["note"]


@pytest.mark.asyncio
async def test_an_own_setting_beats_the_profile_and_can_be_dropped(pool, owner):
    pid, _ = await _profile(pool, owner)
    rid = await _resource(pool, owner, profile_id=pid)
    assert (await store.save_overrides(pool, owner, "farm", rid, {"topic": "Марс"}, base_rev=0))["rev"] == 1
    row = {"id": rid}
    base = await rf.get_profile(pool, owner, pid)
    assert (await profiles.effective(pool, owner, row, base))["topic"] == "Марс"
    with pytest.raises(LifecycleError) as clash:  # второе окно открыло ресурс до первой правки
        await store.save_overrides(pool, owner, "farm", rid, {"topic": "Луна"}, base_rev=0)
    assert clash.value.status == 409
    await store.save_overrides(pool, owner, "farm", rid, {"topic": None}, base_rev=1)
    assert (await profiles.effective(pool, owner, row, base))["topic"] == "космос"


# ── Факты и сверка ───────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_the_daily_check_fills_the_passport_and_does_not_grow_the_log(pool, owner, monkeypatch):
    fakes = _telegram(monkeypatch)
    rid = await _resource(pool, owner, alive_checked_at=None)
    for _ in range(2):
        await pool.execute("UPDATE farm_resources SET alive_checked_at=NULL WHERE id=$1", rid)
        await _tend(pool, owner)
    assert fakes["card"].await_count == 2
    assert (await _fact(pool, owner, rid, "control"))["outcome"] == "confirmed"
    count = "SELECT count(*) FROM rl_fact_events WHERE owner_id=$1 AND ref=$2"
    assert await pool.fetchval(count, owner, rid) == await pool.fetchval(
        "SELECT count(*) FROM rl_facts WHERE owner_id=$1 AND ref=$2", owner, rid)


@pytest.mark.asyncio
async def test_an_old_answer_does_not_replace_a_newer_one(pool, owner):
    rid = await _resource(pool, owner)
    t = datetime.now(timezone.utc)
    seen = {"field": "title", "source": "тест"}
    await store.observe(pool, owner, "farm", rid, [{**seen, "outcome": "confirmed", "value": "Новое", "at": t}])
    await store.observe(pool, owner, "farm", rid, [
        {**seen, "outcome": "confirmed", "value": "Старое", "at": t - timedelta(hours=1)}])
    assert (await _fact(pool, owner, rid, "title"))["value"] == '"Новое"'


@pytest.mark.asyncio
async def test_a_mismatch_is_found_repaired_and_confirmed(pool, owner, monkeypatch):
    fakes = _telegram(monkeypatch, card={"title": "Чужое название"})
    rid = await _resource(pool, owner)
    await executor.request(pool, owner, "farm", rid, "verify")
    assert await runner._has_tend_work(pool, owner)
    assert (await _tend(pool, owner))["checked"] == 1
    item = await store.one(pool, owner, "farm", rid)
    broken = [r["key"] for r in item["assessment"]["requirements"] if r["fix"] == "repair"]
    assert broken == ["title"]
    with pytest.raises(LifecycleError):  # исправлять можно только доказанное расхождение
        await executor.request(pool, owner, "farm", rid, "repair", ["title", "about"])
    assert (await executor.request(pool, owner, "farm", rid, "repair", ["title"]))["queued"]
    assert (await executor.request(pool, owner, "farm", rid, "repair", ["title"]))["already"]
    result = await _tend(pool, owner)
    assert result["repaired"] == 1 and result["notify_owner"]
    assert fakes["edit_channel_title"].await_args.args[2] == "Космос"
    assert (await _fact(pool, owner, rid, "title"))["value"] == '"Космос"'
    assert not await runner._has_tend_work(pool, owner)


@pytest.mark.asyncio
async def test_every_repairable_text_is_saved_after_the_answer(pool, owner, monkeypatch):
    _telegram(monkeypatch, card={"title": "Чужое", "about": "Чужое", "username": "alien_name"})
    rid = await _resource(pool, owner)
    want = {"title": "Космос рядом", "about": "О звёздах", "public": True, "username": "space_near"}
    await store.save_overrides(pool, owner, "farm", rid, want, base_rev=0)
    await executor.request(pool, owner, "farm", rid, "verify")
    await _tend(pool, owner)
    await executor.request(pool, owner, "farm", rid, "repair", ["title", "about", "username"])
    assert (await _tend(pool, owner))["repaired"] == 3
    row = await pool.fetchrow("SELECT title, about, username FROM farm_resources WHERE id=$1", rid)
    assert dict(row) == {k: want[k] for k in ("title", "about", "username")}


@pytest.mark.asyncio
async def test_a_repair_with_a_lost_answer_stays_unknown_and_is_not_repeated(pool, owner, monkeypatch):
    fakes = _telegram(monkeypatch, card={"title": "Чужое"}, edit_channel_title=False)
    rid = await _resource(pool, owner)
    await executor.request(pool, owner, "farm", rid, "verify")
    await _tend(pool, owner)
    await executor.request(pool, owner, "farm", rid, "repair", ["title"])
    await _tend(pool, owner)
    await _tend(pool, owner)
    assert fakes["edit_channel_title"].await_count == 1
    assert await pool.fetchval("SELECT status FROM rl_requests WHERE ref=$1 AND kind='repair'", rid) == "unknown"
    fact = await _fact(pool, owner, rid, "title")
    assert (fact["outcome"], fact["value"]) == ("unknown", '"Чужое"')
    assert (await store.one(pool, owner, "farm", rid))["assessment"]["verdict"] != "ready"


@pytest.mark.asyncio
async def test_a_changed_mind_stops_the_old_repair(pool, owner, monkeypatch):
    fakes = _telegram(monkeypatch, card={"title": "Чужое"})
    rid = await _resource(pool, owner)
    await executor.request(pool, owner, "farm", rid, "verify")
    await _tend(pool, owner)
    await executor.request(pool, owner, "farm", rid, "repair", ["title"])
    await store.save_overrides(pool, owner, "farm", rid, {"title": "Другое"}, base_rev=0)
    await _tend(pool, owner)
    fakes["edit_channel_title"].assert_not_awaited()


@pytest.mark.asyncio
async def test_a_restart_repeats_a_check_but_never_a_repair(pool, owner, monkeypatch):
    fakes = _telegram(monkeypatch)
    rid = await _resource(pool, owner)
    await pool.execute(
        "INSERT INTO rl_requests(owner_id,origin,ref,kind,want,status,started_at) VALUES"
        "($1,'farm',$2,'verify','{}','running',now()-interval '1 hour'),"
        "($1,'farm',$2,'repair','{\"title\":\"Космос\"}','running',now()-interval '1 hour')", owner, rid)
    assert await runner._has_tend_work(pool, owner)
    await _tend(pool, owner)
    states = {r["kind"]: r["status"] for r in await pool.fetch("SELECT kind,status FROM rl_requests WHERE ref=$1", rid)}
    assert states == {"verify": "done", "repair": "unknown"}
    fakes["edit_channel_title"].assert_not_awaited()


@pytest.mark.asyncio
async def test_a_silent_telegram_postpones_the_check(pool, owner, monkeypatch):
    _telegram(monkeypatch, card={"outcome": "error", "error": "Timeout"})
    rid = await _resource(pool, owner)
    await executor.request(pool, owner, "farm", rid, "verify")
    await _tend(pool, owner)
    row = await pool.fetchrow("SELECT status, note, not_before > now() AS later FROM rl_requests WHERE ref=$1", rid)
    assert row["status"] == "pending" and row["later"] and "не ответил" in row["note"]
    assert await _fact(pool, owner, rid, "alive") is None
    assert not await runner._has_tend_work(pool, owner), "отложенная сверка не заводит пустой такт"


@pytest.mark.asyncio
async def test_the_backup_checks_when_the_creator_is_gone(pool, owner, monkeypatch):
    fakes = _telegram(monkeypatch, card={"creator": False, "admin": True})
    dead, backup = await _account(pool, owner, active=False), await _account(pool, owner)
    rid = await _resource(pool, owner, creator_acc_id=dead, backup_acc_id=backup)
    await executor.request(pool, owner, "farm", rid, "verify")
    await _tend(pool, owner)
    acc, _, access = fakes["card"].await_args.args
    assert acc["id"] == backup and access == 0, "access_hash создателя чужой сессии не подходит"
    assert (await _fact(pool, owner, rid, "control"))["value"] == "true"


@pytest.mark.asyncio
async def test_a_timeout_of_a_setter_is_not_a_success(monkeypatch):
    client = AsyncMock()
    client.connect.side_effect = asyncio.TimeoutError()
    monkeypatch.setattr(am, "_make_client", lambda *a, **k: client)
    monkeypatch.setattr(am, "safe_disconnect", AsyncMock())
    assert await am.set_channel_photo("s", 1, b"x") and await am.set_channel_username("s", 1, "space")


# ── Черновики ────────────────────────────────────────────────────────────────

async def _due(pool, rid):
    await pool.execute("UPDATE farm_resources SET next_post_at=now()-interval '1 minute' WHERE id=$1", rid)


@pytest.mark.asyncio
async def test_only_the_approved_text_goes_out_once(pool, owner, monkeypatch):
    fakes = _telegram(monkeypatch)
    pid, _ = await _profile(pool, owner)
    rid = await _resource(pool, owner, profile_id=pid)
    d = await drafts.save(pool, owner, {"ref": str(rid), "body": TEXT})
    await _due(pool, rid)
    await _tend(pool, owner)
    assert fakes["post_to_channel"].await_args.args[2] == "раз", "неодобренный черновик не выходит"
    got = await drafts.approve(pool, owner, int(d["id"]), 1)
    assert got["status"] == "approved"
    for _ in range(2):
        await _due(pool, rid)
        await _tend(pool, owner)
    sent = [c.args[2] for c in fakes["post_to_channel"].await_args_list]
    assert sent == ["раз", TEXT, "раз"]
    assert (await drafts.view(pool, owner, int(d["id"])))["status"] == "published"


@pytest.mark.asyncio
async def test_an_edit_or_a_new_purpose_voids_the_approval(pool, owner, monkeypatch):
    fakes = _telegram(monkeypatch)
    pid, _ = await _profile(pool, owner)
    rid = await _resource(pool, owner, profile_id=pid)
    d = int((await drafts.save(pool, owner, {"ref": str(rid), "body": TEXT}))["id"])
    await drafts.approve(pool, owner, d, 1)
    edited = await drafts.save(pool, owner, {"body": TEXT + " Удачи.", "version": 1}, d)
    assert edited["status"] == "draft" and len(edited["versions"]) == 2
    with pytest.raises(LifecycleError):
        await drafts.approve(pool, owner, d, 1)
    await drafts.approve(pool, owner, d, 2)
    await rf.save_profile(pool, owner, {"id": pid, "topic": "рыбалка"})
    assert (await drafts.listing(pool, owner))["items"][0]["stale"]
    await _due(pool, rid)
    await _tend(pool, owner)
    assert fakes["post_to_channel"].await_args.args[2] == "раз"
    assert (await drafts.view(pool, owner, d))["status"] == "draft"


@pytest.mark.asyncio
@pytest.mark.parametrize("reply,status", [
    ({"error": "Timeout при подключении"}, "unknown"), ({"error": "Нет прав для публикации"}, "refused"),
    ({"error": "Флуд-лимит", "flood_wait": 30}, "approved")])
async def test_an_unsent_draft_says_what_happened(pool, owner, monkeypatch, reply, status):
    fakes = _telegram(monkeypatch, post_to_channel=reply)
    monkeypatch.setattr(op_worker, "_note_flood_penalty", AsyncMock())
    rid = await _resource(pool, owner)
    d = int((await drafts.save(pool, owner, {"ref": str(rid), "body": TEXT}))["id"])
    await drafts.approve(pool, owner, d, 1)
    await _due(pool, rid)
    await _tend(pool, owner)
    assert fakes["post_to_channel"].await_args.args[2] == TEXT
    assert (await drafts.view(pool, owner, d))["status"] == status


@pytest.mark.asyncio
async def test_a_stored_resource_does_not_publish(pool, owner, monkeypatch):
    fakes = _telegram(monkeypatch)
    pid, _ = await _profile(pool, owner)
    rid = await _resource(pool, owner, profile_id=pid)
    await store.save_overrides(pool, owner, "farm", rid, {"purpose": "archive"}, base_rev=0)
    await _due(pool, rid)
    await _tend(pool, owner)
    fakes["post_to_channel"].assert_not_awaited()
    assert not await runner._has_tend_work(pool, owner)


# ── API ──────────────────────────────────────────────────────────────────────

@pytest_asyncio.fixture
async def http(pool, monkeypatch):
    from services import mini_app_api, mini_app_farm, mini_app_resource_lifecycle, operation_bus
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: SECRET)
    monkeypatch.setenv("BOT_TOKEN", SECRET)
    monkeypatch.setattr(operation_bus, "submit", AsyncMock(return_value=1))
    app = web.Application()
    mini_app_farm.setup_routes(app, pool)
    mini_app_resource_lifecycle.setup_routes(app, pool)
    async with TestClient(TestServer(app)) as client:
        async def call(method, path, uid, data=None):
            from services.mini_app_auth import make_token
            headers = {"Authorization": "Bearer " + make_token(uid, SECRET)} if uid else {}
            async with client.request(method, "/api/miniapp" + path, json=data, headers=headers) as res:
                return res.status, await res.json()
        yield call


@pytest.mark.asyncio
async def test_another_owner_sees_and_changes_nothing(pool, owner, http):
    pid, _ = await _profile(pool, owner)
    rid = await _resource(pool, owner, profile_id=pid)
    did = (await drafts.save(pool, owner, {"ref": str(rid), "body": TEXT}))["id"]
    alien, base = owner + 1, f"/lifecycle/resources/farm/{rid}"
    calls = [("GET", base, None), ("POST", base + "/settings", {"changes": {"topic": "x"}, "base_rev": 0}),
             ("POST", base + "/restore", {"rev": 1, "base_rev": 1}), ("POST", base + "/verify", {}),
             ("POST", base + "/repair", {"fields": ["title"]}), ("GET", f"/lifecycle/profiles/{pid}/history", None),
             ("POST", f"/lifecycle/profiles/{pid}/restore", {"rev": 1, "base_rev": 1}),
             ("GET", f"/lifecycle/drafts/{did}", None), ("POST", f"/lifecycle/drafts/{did}", {"body": "x", "version": 1}),
             ("POST", f"/lifecycle/drafts/{did}/approve", {"version": 1}),
             ("POST", f"/lifecycle/drafts/{did}/withdraw", {}),
             ("POST", "/lifecycle/drafts/plan", {"ref": str(rid), "bodies": ["a", "b"], "every_days": 1,
                                                 "start": "2027-01-01T09:00:00+00:00"}),
             ("POST", "/lifecycle/drafts", {"ref": str(rid), "body": TEXT})]
    for method, path, data in calls:
        status, body = await http(method, path, alien, data)
        assert status == 404, (path, status, body)
        assert (await http(method, path, 0, data))[0] == 401
    assert (await http("GET", "/lifecycle/overview", alien))[1]["total"] == 0
    assert await pool.fetchval("SELECT count(*) FROM rl_revisions WHERE owner_id=$1", alien) == 0


@pytest.mark.asyncio
async def test_the_whole_path_through_the_api(pool, owner, http, monkeypatch):
    _telegram(monkeypatch, card={"title": "Чужое"})
    pid, _ = await _profile(pool, owner)
    rid = await _resource(pool, owner, profile_id=pid)
    base = f"/lifecycle/resources/farm/{rid}"
    status, seen = await http("GET", "/lifecycle/overview?origin=farm", owner)
    assert status == 200 and seen["items"][0]["verdict"] == "not_ready"  # публикаций ещё не было
    status, saved = await http("POST", base + "/settings", owner, {"changes": {"about": "О звёздах"}, "base_rev": 0})
    assert status == 200 and saved["rev"] == 1
    status, bad = await http("POST", base + "/settings", owner, {"changes": {"about": "x" * 300}, "base_rev": 1})
    assert status == 400 and "255" in bad["error"]
    assert (await http("POST", base + "/verify", owner, {}))[1]["queued"]
    await _tend(pool, owner)
    view = (await http("GET", base, owner))[1]["passport"]
    fields = {f["field"]: f for f in view["facts"]}
    assert fields["title"]["matches"] is False and fields["title"]["have"] == "Чужое"
    assert fields["about"]["matches"] is False and fields["about"]["layer"] == "Настройка ресурса"
    assert view["requests"][0]["status"] == "done" and view["revisions"][0]["changes"][0]["after"] == "О звёздах"
    status, plan = await http("POST", "/lifecycle/lab/simulate", owner, {
        "kind": "channel", "variants": [{"name": "А", "values": {"public": True}}], "faults": ["none", "creator_lost"]})
    assert status == 200 and [c["verdict"] for c in plan["variants"][0]["cells"]] == ["ready", "not_ready"]
    status, error = await http("DELETE", f"/farm/profiles/{pid}", owner)
    assert status == 409 and "Выберите профиль" in error["error"]


@pytest.mark.asyncio
async def test_catalogues_of_channels_and_bots_have_passports_too(pool, owner):
    acc = await _account(pool, owner)
    cid = await pool.fetchval(
        "INSERT INTO managed_channels(owner_id,acc_id,channel_id,title,username,is_creator,tg_blocked_at) "
        "VALUES($1,$2,77,'Каталог','space_cat',TRUE,now()) RETURNING id", owner, acc)
    bid = await pool.fetchval(
        "INSERT INTO managed_bots(token,bot_id,username,first_name,added_by,last_ok_at) "
        "VALUES($1,$2,'help_bot','Помощник',$3,now()) RETURNING id", uuid.uuid4().hex, uuid.uuid4().int % 10**12, owner)
    channel = await store.passport_view(pool, owner, "channel", cid)
    assert channel["assessment"]["verdict"] == "not_ready"
    assert channel["can_verify"] and not channel["can_repair"]
    bot = await store.passport_view(pool, owner, "bot", bid)
    assert next(f for f in bot["facts"] if f["field"] == "alive")["state"] == "confirmed"
    assert "token" not in str(bot).lower().replace("токен", "")


# ── Сверка вне фермы ─────────────────────────────────────────────────────────

async def _catalogue(pool, owner, **cols):
    base = {"owner_id": owner, "acc_id": await _account(pool, owner), "channel_id": uuid.uuid4().int % 10**12,
            "title": "Каталог", "username": "space_cat", "is_creator": True, "access_hash": 5, **cols}
    names, marks = ", ".join(base), ", ".join(f"${i + 1}" for i in range(len(base)))
    return await pool.fetchval(f"INSERT INTO managed_channels({names}) VALUES({marks}) RETURNING id", *base.values())


@pytest.mark.asyncio
async def test_a_catalogue_channel_is_verified_to_a_conclusion(pool, owner, http, monkeypatch):
    """Канал вне фермы не должен навсегда оставаться «Неизвестно»: сверка доводит его до вывода."""
    fakes = _telegram(monkeypatch, card={"title": "Каталог", "username": "space_cat", "content": True})
    cid = await _catalogue(pool, owner)
    path = f"/lifecycle/resources/channel/{cid}"
    assert (await http("GET", path, owner))[1]["passport"]["assessment"]["verdict"] == "unknown"
    assert (await http("POST", path + "/repair", owner, {"fields": ["title"]}))[0] == 409
    assert (await http("POST", path + "/verify", owner, {}))[1]["queued"]
    assert await runner._has_tend_work(pool, owner), "сверку должен взять плановый проход и без фермы"
    await _tend(pool, owner)
    got = (await http("GET", path, owner))[1]["passport"]
    assert got["requests"][0]["status"] == "done", got["requests"]
    assert got["assessment"]["verdict"] == "ready", got["assessment"]
    assert fakes["card"].await_args.args[2] == 5, "адрес канала берётся из каталога"


@pytest.mark.asyncio
async def test_an_empty_catalogue_channel_is_not_ready(pool, owner, monkeypatch):
    _telegram(monkeypatch, card={"title": "Каталог", "username": "space_cat", "content": False})
    cid = await _catalogue(pool, owner)
    await executor.request(pool, owner, "channel", cid, "verify")
    await _tend(pool, owner)
    got = (await store.one(pool, owner, "channel", cid))["assessment"]
    assert [r["key"] for r in got["requirements"] if r["ok"] is False] == ["content"], got


@pytest.mark.asyncio
async def test_a_catalogue_bot_is_verified_by_its_token(pool, owner, monkeypatch):
    seen = AsyncMock(return_value={"outcome": "ok", "bot": True, "creator": True, "title": "Помощник", "about": "Отвечает",
                                   "short_info": "", "avatar": True, "username": "help_bot"})
    monkeypatch.setattr(ops.tg, "bot_card", seen)
    _telegram(monkeypatch)
    bid = await pool.fetchval(
        "INSERT INTO managed_bots(token,bot_id,username,first_name,added_by) VALUES($1,$2,'help_bot','Помощник',$3) "
        "RETURNING id", "synthetic-" + uuid.uuid4().hex, uuid.uuid4().int % 10**12, owner)
    await executor.request(pool, owner, "bot", bid, "verify")
    await _tend(pool, owner)
    assert seen.await_args.args[0].startswith("synthetic-")
    assert (await store.one(pool, owner, "bot", bid))["assessment"]["verdict"] == "ready"


@pytest.mark.asyncio
async def test_a_list_is_verified_at_once_and_only_ones_own(pool, owner, http):
    mine = [await _resource(pool, owner) for _ in range(3)]
    gone = await _resource(pool, owner, status="transferred")
    refs = [str(r) for r in [*mine, gone]]
    status, alien = await http("POST", "/lifecycle/verify", owner + 1, {"origin": "farm", "refs": refs})
    assert status == 200 and alien["queued"] == 0
    assert (await http("POST", "/lifecycle/verify", owner, {"origin": "farm", "refs": refs}))[1]["queued"] == 3
    assert (await http("POST", "/lifecycle/verify", owner, {"origin": "farm", "refs": refs}))[1]["queued"] == 0
    assert (await http("POST", "/lifecycle/verify", owner, {"origin": "farm", "refs": ["1x"]}))[0] == 404


# ── Выдача по готовности ─────────────────────────────────────────────────────

async def _aged(pool, owner, **cols):
    rid = await _resource(pool, owner, status="ready", created_at=store.now() - timedelta(days=40), **cols)
    await pool.execute("INSERT INTO farm_post_log(resource_id,owner_id,ok,source,posted_at,slot_at) "
                       "VALUES($1,$2,TRUE,'template',now(),now())", rid, owner)
    return rid


@pytest.mark.asyncio
async def test_an_order_takes_only_what_is_proven_ready(pool, owner, http, monkeypatch):
    """Срок выдержали все трое. Один доступен, у второго потеряны права, третий давно не сверялся."""
    _telegram(monkeypatch, card={"about": None})
    good, lost, unseen = [await _aged(pool, owner) for _ in range(3)]
    ok = [executor.seen(f, "confirmed", v, source="Тест") for f, v in
          (("alive", True), ("control", True), ("title", "Космос"))]
    await store.observe(pool, owner, "farm", good, ok)
    await store.observe(pool, owner, "farm", lost, [*ok[:1], executor.seen("control", "confirmed", False, source="Тест"), ok[2]])
    body = {"kind": "channel", "quantity": 3, "recipients": "@recipient_a"}
    status, made = await http("POST", "/farm/orders", owner, body)
    assert status == 200 and made["reserved"] == 1, made
    oid = int(made["order"]["id"])
    taken = await pool.fetch("SELECT resource_id FROM farm_order_items WHERE order_id=$1", oid)
    assert [r["resource_id"] for r in taken] == [good]
    held = (await http("GET", f"/farm/orders/{oid}", owner))[1]["order"]["held"]
    assert (held["unknown"], held["not_ready"]) == (1, 1) and held["causes"][0]["title"] == "Права владельца подтверждены"
    # Неизвестный сам ушёл на сверку и после ответа Telegram попадает в заказ.
    assert await pool.fetchval("SELECT ref FROM rl_requests WHERE owner_id=$1 AND status='pending'", owner) == unseen
    await _tend(pool, owner)
    assert await rf.fill_order(pool, owner, oid) == 1
    assert await pool.fetchval("SELECT status FROM farm_resources WHERE id=$1", lost) == "ready"
    # Повторный подбор не заказывает ту же сверку по кругу.
    await rf.fill_order(pool, owner, oid)
    assert await pool.fetchval("SELECT count(*) FROM rl_requests WHERE owner_id=$1", owner) == 1


@pytest.mark.asyncio
async def test_the_old_rule_stays_available_by_choice(pool, owner, http):
    await _aged(pool, owner)
    body = {"kind": "channel", "quantity": 1, "recipients": "@recipient_a", "only_ready": False}
    assert (await http("POST", "/farm/orders", owner, body))[1]["reserved"] == 1


# ── Потеря аккаунта и план ───────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_losing_an_account_shows_what_stops_and_changes_nothing(pool, owner, http):
    a, b = await _account(pool, owner), await _account(pool, owner)
    alone = await _resource(pool, owner, creator_acc_id=a)
    backed = await _resource(pool, owner, creator_acc_id=a, backup_acc_id=b)
    await _resource(pool, owner, creator_acc_id=b)
    before = await pool.fetch("SELECT * FROM farm_resources WHERE owner_id=$1 ORDER BY id", owner)
    first = (await http("POST", "/lifecycle/lab/outage", owner, {"accounts": []}))[1]
    assert first["result"] is None
    assert {x["id"]: (x["resources"], x["alone"]) for x in first["accounts"]} == {a: (2, 1), b: (2, 1)}
    got = (await http("POST", "/lifecycle/lab/outage", owner, {"accounts": [a]}))[1]["result"]
    assert [x["ref"] for x in got["stopped"]] == [str(alone)]
    assert [(x["ref"], x["by"]) for x in got["kept"]] == [(str(backed), b)]
    both = (await http("POST", "/lifecycle/lab/outage", owner, {"accounts": [a, b]}))[1]["result"]
    assert len(both["stopped"]) == 3 and both["after"]["not_ready"] == 3
    assert before == await pool.fetch("SELECT * FROM farm_resources WHERE owner_id=$1 ORDER BY id", owner)
    assert (await http("POST", "/lifecycle/lab/outage", owner + 1, {"accounts": [a]}))[1]["result"]["stopped"] == []


@pytest.mark.asyncio
async def test_a_plan_is_created_whole_or_not_at_all(pool, owner, http):
    rid = await _resource(pool, owner)
    plan = {"ref": str(rid), "bodies": [TEXT, TEXT + " Второй."], "every_days": 2, "start": "2027-01-01T09:00:00+03:00"}
    for wrong in ({"bodies": [TEXT, ""]}, {"bodies": [TEXT, TEXT]}, {"every_days": 0}, {"start": None}, {"bodies": [TEXT]}):
        assert (await http("POST", "/lifecycle/drafts/plan", owner, {**plan, **wrong}))[0] == 400, wrong
    assert (await http("GET", "/lifecycle/drafts", owner))[1]["total"] == 0
    assert (await http("POST", "/lifecycle/drafts/plan", owner, plan))[1]["created"] == 2
    items = (await http("GET", "/lifecycle/drafts", owner))[1]["items"]
    days = sorted(datetime.fromisoformat(i["publish_after"]) for i in items)
    assert days[1] - days[0] == timedelta(days=2) and {i["status"] for i in items} == {"draft"}
