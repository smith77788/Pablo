"""A publishable digest contains explicit public profiles and honest queue receipts."""
import asyncio
import json
import logging
from datetime import UTC, datetime

import asyncpg
import pytest
from services import community_ai as ai, community_builder as cb
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401

OWNER = 923711
PRIVATE = "SYNTHETIC_PRIVATE_DIGEST_TOKEN"


async def seed(pool):
    cid = await pool.fetchval(
        "INSERT INTO cb_communities(owner_id,tg_chat_id,status,ai_settings) "
        "VALUES($1,-923711,'deployed',$2::jsonb) RETURNING id",
        OWNER, json.dumps({"daily_digest": True, "daily_hour": 0, "weekly_digest": False,
                           "autonomy": "auto"}))
    for uid, label, vis, banned, active in [
        (1, "VISIBLE_PUBLIC_PROFILE", "public", False, True),
        (2, "PRIVATE_ADMIN_PROFILE", "admins", False, True),
        (3, "PRIVATE_MEMBERS_PROFILE", "members", False, True),
        (4, "BANNED_PUBLIC_PROFILE", "public", True, True),
        (5, "LEFT_PUBLIC_PROFILE", "public", False, False),
    ]:
        await pool.execute(
            "INSERT INTO cb_members(community_id,tg_user_id,full_name,specialization,company,visibility,banned,in_chat) "
            "VALUES($1,$2,$3,$3,$3,$4,$5,$6)", cid, uid, label, vis, banned, active)
    return cid


@pytest.mark.asyncio
async def test_publishable_digest_only_names_public_live_profiles(migrated_local_dsn):
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        cid = await seed(pool)
        com = await cb.get_community(pool, OWNER, cid)
        draft = await ai.build_digest(pool, com, "daily")
        body = draft["body"]
        assert "VISIBLE_PUBLIC_PROFILE" in body
        for name in ("PRIVATE_ADMIN_PROFILE", "PRIVATE_MEMBERS_PROFILE",
                     "BANNED_PUBLIC_PROFILE", "LEFT_PUBLIC_PROFILE"):
            assert name not in body
        assert await pool.fetchval("SELECT body FROM cb_ai_drafts WHERE id=$1", draft["id"]) == body


@pytest.mark.asyncio
async def test_revoked_public_profile_does_not_create_identifying_digest(migrated_local_dsn):
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        cid = await seed(pool)
        await pool.execute("UPDATE cb_members SET visibility='admins' WHERE community_id=$1 AND tg_user_id=1", cid)
        com = await cb.get_community(pool, OWNER, cid)
        assert await ai.build_digest(pool, com, "daily") is None
        assert await pool.fetchval("SELECT count(*) FROM cb_ai_drafts WHERE community_id=$1", cid) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["queued", "lost_ack", "reject_before_commit", "malformed_ack", "draft_unknown", "draft_lost_ack"])
async def test_schedule_reports_only_confirmed_local_receipts(migrated_local_dsn, monkeypatch, caplog, case):
    from bot.utils import subscription
    from services import immunity_engine, op_submit_wake
    from services.organism import spine
    async def yes(*args, **kwargs):
        return True
    async def noop(*args, **kwargs):
        return None
    monkeypatch.setattr(subscription, "require_plan", yes)
    monkeypatch.setattr(immunity_engine, "check_policy", noop)
    monkeypatch.setattr(spine, "emit", noop)
    wakes = []
    monkeypatch.setattr(op_submit_wake, "poke", lambda: wakes.append(1))
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        cid = await seed(pool)
        actual = ai.approve_and_publish
        calls = []
        async def submit(*args, **kwargs):
            calls.append(1)
            if case == "reject_before_commit":
                raise RuntimeError(PRIVATE)
            if case == "malformed_ack":
                return True
            opid = await actual(*args, **kwargs)
            if case == "lost_ack":
                raise RuntimeError(PRIVATE)
            return opid
        monkeypatch.setattr(ai, "approve_and_publish", submit)
        if case in ("draft_unknown", "draft_lost_ack"):
            actual_build = ai.build_digest
            async def fail(*args, **kwargs):
                if case == "draft_lost_ack":
                    await actual_build(*args, **kwargs)
                raise RuntimeError(PRIVATE)
            monkeypatch.setattr(ai, "build_digest", fail)
        result = await ai.schedule_tick(pool, datetime.now(UTC))
        assert result == {
            "drafts": 0 if case.startswith("draft_") else 1,
            "queued_publications": int(case == "queued"),
            "draft_unconfirmed": int(case.startswith("draft_")),
            "queue_unconfirmed": int(case in ("lost_ack", "reject_before_commit", "malformed_ack")),
        }
        assert "published" not in result and PRIVATE not in caplog.text
        assert len(calls) == (0 if case.startswith("draft_") else 1)
        rows = await pool.fetch("SELECT status,op_id FROM cb_ai_drafts WHERE community_id=$1", cid)
        if case in ("queued", "lost_ack"):
            assert len(rows) == 1 and rows[0]["status"] != "published" and rows[0]["op_id"]
            assert await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1", rows[0]["op_id"]) == "pending"
            assert len(wakes) == 1
        elif case in ("reject_before_commit", "malformed_ack", "draft_lost_ack"):
            assert len(rows) == 1 and rows[0]["status"] == "draft" and rows[0]["op_id"] is None
            assert not wakes
        else:
            assert not rows and not wakes
        if case != "draft_unknown":
            assert await ai.schedule_tick(pool, datetime.now(UTC)) == {
                "drafts": 0, "queued_publications": 0, "draft_unconfirmed": 0, "queue_unconfirmed": 0}
            assert len(calls) == (0 if case == "draft_lost_ack" else 1)


@pytest.mark.asyncio
async def test_background_stages_continue_without_logging_private_exception(monkeypatch, caplog):
    from services import community_agents, community_core
    calls = []
    def failure(key):
        async def f(*args, **kwargs):
            calls.append(key)
            raise RuntimeError(PRIVATE)
        return f
    monkeypatch.setattr(ai, "schedule_tick", failure("digest"))
    monkeypatch.setattr(ai, "graph_tick", failure("graph"))
    monkeypatch.setattr(community_agents, "tick", failure("agents"))
    monkeypatch.setattr(community_core, "run_tick", failure("core"))
    sleeps = 0
    async def sleep(*args):
        nonlocal sleeps
        sleeps += 1
        if sleeps > 1:
            raise asyncio.CancelledError
    monkeypatch.setattr(ai.asyncio, "sleep", sleep)
    with caplog.at_level(logging.WARNING):
        with pytest.raises(asyncio.CancelledError):
            await ai.run_loop(None, interval=1)
    assert calls == ["digest", "graph", "agents", "core"]
    assert PRIVATE not in caplog.text
    assert not any(r.exc_info for r in caplog.records if r.name == ai.log.name)


@pytest.mark.asyncio
@pytest.mark.parametrize(("period", "manual", "public_profile"), [
    ("daily", False, True), ("weekly", False, True),
    ("daily", True, True), ("daily", False, False),
])
async def test_new_digest_does_not_copy_unproven_kb_titles(
        migrated_local_dsn, period, manual, public_profile):
    from services import community_society as soc
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        cid = await seed(pool)
        if not public_profile:
            await pool.execute("UPDATE cb_members SET visibility='admins' WHERE community_id=$1", cid)
        # An active article may be private, pending, or have a positive ID
        # that refers to a different revision/audience. None proves the
        # current title is approved for the digest destination.
        for title, mid in [
            ("SYNTHETIC_PRIVATE_KB_UNPUBLISHED", None),
            ("SYNTHETIC_PRIVATE_KB_RESERVED", -1),
            ("SYNTHETIC_KB_PRIOR_POSITIVE_ID", 112233),
            ("SYNTHETIC_KB_ORIGINAL_TITLE", 112234),
        ]:
            article = await soc.kb_save(pool, cid, {"title": title, "body": "Synthetic body"})
            await pool.execute("UPDATE cb_kb_articles SET tg_message_id=$2 WHERE id=$1", article["id"], mid)
            if mid == 112234:
                edited = await soc.kb_save(pool, cid, {"id": article["id"], "title": "SYNTHETIC_KB_EDITED_PRIVATE",
                                                 "body": "Synthetic edited body", "section_key": "changed"})
                assert edited["tg_message_id"] == mid
        before = [dict(r) for r in await pool.fetch(
            "SELECT * FROM cb_kb_articles WHERE community_id=$1 ORDER BY id", cid)]
        com = await cb.get_community(pool, OWNER, cid)
        draft = await ai.build_digest(pool, com, period, manual=manual)
        if public_profile:
            assert draft is not None and "VISIBLE_PUBLIC_PROFILE" in draft["body"]
            assert "SYNTHETIC_KB_" not in draft["body"] and "SYNTHETIC_PRIVATE_KB_" not in draft["body"]
            assert await pool.fetchval("SELECT body FROM cb_ai_drafts WHERE id=$1", draft["id"]) == draft["body"]
        else:
            assert draft is None
            assert await pool.fetchval("SELECT count(*) FROM cb_ai_drafts WHERE community_id=$1", cid) == 0
        after = [dict(r) for r in await pool.fetch(
            "SELECT * FROM cb_kb_articles WHERE community_id=$1 ORDER BY id", cid)]
        assert after == before


@pytest.mark.asyncio
@pytest.mark.parametrize("has_confirmed", [False, True])
async def test_digest_listing_requires_saved_prior_receipt(migrated_local_dsn, has_confirmed):
    from services import community_society as soc
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        cid = await seed(pool)
        await pool.execute("UPDATE cb_members SET visibility='admins' WHERE community_id=$1", cid)
        foreign = await pool.fetchval("INSERT INTO cb_communities(owner_id,tg_chat_id) VALUES($1,-923712) RETURNING id", OWNER)
        cases = [
            ("UNCONFIRMED_PENDING_SEND", "published", None, cid),
            ("UNCONFIRMED_ZERO_ID", "published", 0, cid),
            ("UNCONFIRMED_NEGATIVE_ID", "published", -1, cid),
            ("EXCLUDED_APPROVED", "approved", 444, cid),
            ("EXCLUDED_REJECTED", "rejected", 445, cid),
            ("EXCLUDED_CLOSED", "closed", 446, cid),
            ("FOREIGN_CONFIRMED", "published", 447, foreign),
        ]
        if has_confirmed:
            cases.append(("SAVED_PRIOR_LISTING", "published", 448, cid))
        for title, status, mid, community_id in cases:
            row = await soc.create_listing(pool, community_id, "offer", title=title, status=status)
            await pool.execute("UPDATE cb_listings SET tg_message_id=$2 WHERE id=$1", row["id"], mid)
        before = [dict(r) for r in await pool.fetch("SELECT * FROM cb_listings ORDER BY id")]
        com = await cb.get_community(pool, OWNER, cid)
        draft = await ai.build_digest(pool, com, "daily")
        if has_confirmed:
            assert draft is not None
            assert "SAVED_PRIOR_LISTING" in draft["body"]
            for title, _, _, _ in cases:
                if title != "SAVED_PRIOR_LISTING":
                    assert title not in draft["body"]
            assert "Новые предложения" not in draft["body"]
        else:
            assert draft is None
            assert await pool.fetchval("SELECT count(*) FROM cb_ai_drafts WHERE community_id=$1", cid) == 0
        assert [dict(r) for r in await pool.fetch("SELECT * FROM cb_listings ORDER BY id")] == before
