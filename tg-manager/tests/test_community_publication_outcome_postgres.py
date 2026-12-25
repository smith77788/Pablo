"""Declining a community publication claim does not confirm a new send."""
import asyncio
import json

import asyncpg
import pytest

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401


def _first_method(target):
    # ИИ-публикации и материалы базы знаний сначала идут форматированным
    # сообщением Telegram (services/community_post_format.py).
    return "sendRichMessage" if target in ("kb", "draft") else "sendMessage"


def _table(target):
    return {"listing": "cb_listings", "event": "cb_events", "kb": "cb_kb_articles"}[target]


async def _new_material(pool, target, community, title, status, mid):
    if target == "listing":
        return await pool.fetchval(
            """INSERT INTO cb_listings (community_id,kind,title,status,tg_message_id)
               VALUES ($1,'offer',$2,$3,$4) RETURNING id""", community, title, status, mid)
    if target == "event":
        return await pool.fetchval(
            """INSERT INTO cb_events (community_id,kind,title,status,tg_message_id)
               VALUES ($1,'event',$2,$3,$4) RETURNING id""", community, title, status, mid)
    return await pool.fetchval(
        """INSERT INTO cb_kb_articles (community_id,title,body,status,tg_message_id)
           VALUES ($1,$2,'Test body',$3,$4) RETURNING id""", community, title, status, mid)


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ("listing", "event", "kb"))
async def test_community_publication_needs_current_receipt(monkeypatch, migrated_local_dsn, target):  # noqa: F811
    from services import community_builder as cb, op_status, op_worker

    calls = []
    entered = asyncio.Event()
    release = asyncio.Event()

    async def noop(*_args, **_kwargs):
        return None

    async def thread(*_args):
        return True, 73

    async def not_cancelled():
        return False

    class Transport:
        async def call(self, method, **kwargs):
            calls.append((method, kwargs["chat_id"], kwargs["message_thread_id"]))
            entered.set()
            await asyncio.wait_for(release.wait(), 4)
            return {"message_id": 702}

    class Session:
        close = staticmethod(noop)

    async def transport():
        return Session(), Transport()

    monkeypatch.setattr(cb, "_publish_thread", thread)
    monkeypatch.setattr(op_worker, "_community_tg", transport)
    monkeypatch.setattr(op_worker, "_community_hooks", lambda *_: cb.Hooks(
        is_cancelled=not_cancelled, progress=noop, declare_total=noop, pause=noop))

    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        owner = 987123
        create = "INSERT INTO cb_communities(owner_id,tg_chat_id) VALUES($1,$2) RETURNING id"
        cid = await pool.fetchval(create, owner, -701)
        other_cid = await pool.fetchval(create, owner + 1, -799)
        published = "active" if target == "kb" else "published"
        eligible = {"listing": "approved", "event": "draft", "kb": "active"}[target]
        rejected = {"listing": "rejected", "event": "cancelled", "kb": "archived"}[target]

        async def invoke(oid, actor=owner, community=cid):
            params = {"target": target, "id": oid, "community_id": community}
            qid = await pool.fetchval(
                """INSERT INTO operation_queue(owner_id,op_type,status,params)
                   VALUES ($1,'community_publish','pending',$2::jsonb) RETURNING id""",
                actor, json.dumps(params))
            return await op_worker._exec_community_publish(pool, None, qid, actor, params)

        async def read(oid):
            return await pool.fetchrow(f"SELECT status,tg_message_id FROM {_table(target)} WHERE id=$1", oid)

        def assert_not_current(result):
            assert result["ok"] == 0 and result["skipped"] == 1 and "message_id" not in result
            assert op_status.classify_final(result["status"], result["ok"], done_items=0, total_items=1) == "partial"
            assert "не подтверждён" in result["summary"]
            assert "В этой попытке" in result["summary"]

        for mid in ((0, -1, 701) if target == "kb" else (None, 0, -1, 701)):
            oid = await _new_material(pool, target, cid, f"Saved {mid}", published, mid)
            before = await read(oid)
            assert_not_current(await invoke(oid))
            assert await read(oid) == before

        rejected_id = await _new_material(
            pool, target, cid, "Unavailable", rejected, 701 if target == "kb" else None)
        assert_not_current(await invoke(rejected_id))
        foreign = await _new_material(pool, target, other_cid, "Foreign", published, 778)
        assert_not_current(await invoke(foreign))
        assert (await invoke(foreign, community=other_cid))["status"] == "failed"
        assert tuple(await read(foreign)) == (published, 778)
        assert_not_current(await invoke(99999999))

        assert calls == []

        # A re-approved listing or a rescheduled event may retain a positive
        # ID. A concurrent denied attempt cannot credit that ID to this send.
        oid = await _new_material(pool, target, cid, "New send", eligible, None if target == "kb" else 701)
        first = asyncio.create_task(invoke(oid))
        try:
            await asyncio.wait_for(entered.wait(), 4)
            concurrent = await invoke(oid)
        finally:
            release.set()
            sent = await first
        assert calls == [(_first_method(target), -701, 73)]
        assert sent["status"] == "done" and sent["ok"] == 1 and sent["message_id"] == 702
        assert (await read(oid))["tg_message_id"] == 702
        assert_not_current(concurrent)
        assert_not_current(await invoke(oid))
        assert calls == [(_first_method(target), -701, 73)]

@pytest.mark.asyncio
async def test_unconfirmed_publication_does_not_offer_or_enqueue_a_replay(monkeypatch, migrated_local_dsn):  # noqa: F811
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from services import community_builder as cb, mini_app_api, mini_app_operations, operation_bus as bus
    from services.mini_app_auth import make_token

    owner, outsider = 987125, 987126
    secret = "1:synthetic-community-review-offline"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    header = {"Authorization": "Bearer " + make_token(owner, secret)}
    foreign = {"Authorization": "Bearer " + make_token(outsider, secret)}
    params = {"target": "listing", "community_id": 1, "id": 1}
    held = cb._publication_not_admitted()
    assert held["community_publication_unconfirmed"] is True

    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        op_id = await pool.fetchval(
            """INSERT INTO operation_queue(owner_id,op_type,status,params,result,total_items,done_items)
               VALUES ($1,'community_publish','partial',$2::jsonb,$3::jsonb,1,0) RETURNING id""",
            owner, json.dumps(params), json.dumps(held))
        reason = bus.COMMUNITY_PUBLICATION_REVIEW_MESSAGE
        app = web.Application()
        mini_app_operations.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            path = f"/api/miniapp/operation/{op_id}"
            r = await client.get(path, headers=header)
            assert r.status == 200, await r.text()
            card = await r.json()
            assert card["publication_hold"] is True and card["project_review_message"] == reason
            assert not any(x["fn"] == "retryOp" for x in card["quick_actions"])
            r = await client.get("/api/miniapp/operations", headers=header)
            assert r.status == 200, await r.text()
            row = next(x for x in (await r.json())["operations"] if x["id"] == op_id)
            assert row["publication_hold"] is True
            assert (await client.get(path, headers=foreign)).status == 404
            r = await client.post(path + "/retry", headers=header)
            assert r.status == 409 and reason in str(await r.json())
            r = await client.get(path + "/editable", headers=header)
            assert r.status == 409 and reason in str(await r.json())
            r = await client.post(path + "/clone", headers=header, json={})
            assert r.status == 409 and reason in str(await r.json())
        assert (await bus.resubmit_one(pool, outsider, op_id))["code"] == 404
        reply = await bus.resubmit_one(pool, owner, op_id)
        assert reply["code"] == 409 and reply["reason"] == reason
        for flag in ("retry_of_op", "cloned_from_op"):
            with pytest.raises(bus.ProjectPublishReviewRequired, match="Итог публикации не подтверждён"):
                await bus.submit(pool, owner, "community_publish", {**params, flag: op_id}, total_items=1)
        assert (await bus.resubmit_unfinished(pool, owner))["retried"] == 0
        assert await pool.fetchval("SELECT count(*) FROM operation_queue WHERE owner_id=$1", owner) == 1


def test_review_hold_without_replay_controls_in_chromium():
    import os
    from pathlib import Path
    import subprocess
    import sys

    from tests.browser_env import browser_missing_reason

    reason = browser_missing_reason()
    if reason:
        pytest.skip(reason)
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["node", "--test", "--test-name-pattern=unresolved community publication",
         "deploy/scripts/check_operation_wall_time_dom.mjs"],
        cwd=root, env={**os.environ, "PYTHON": sys.executable},
        capture_output=True, text=True, timeout=90, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "pass 2" in result.stdout, result.stdout + result.stderr


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ("listing", "event", "kb", "draft"))
async def test_community_send_needs_a_positive_provider_id(monkeypatch, migrated_local_dsn, target):  # noqa: F811
    from services import community_builder as cb, op_status, op_worker

    async def noop(*_args):
        return None

    async def thread(*_args):
        return True, 73

    attempts, progress = [], []
    payload = None

    async def count_progress(n):
        progress.append(n)

    class Transport:
        async def call(self, method, **kwargs):
            attempts.append((method, kwargs["chat_id"], kwargs["message_thread_id"]))
            return payload

    class Session:
        close = staticmethod(noop)

    async def transport():
        return Session(), Transport()

    monkeypatch.setattr(cb, "_publish_thread", thread)
    monkeypatch.setattr(op_worker, "_community_tg", transport)
    monkeypatch.setattr(op_worker, "_community_hooks", lambda *_: cb.Hooks(
        is_cancelled=noop, progress=count_progress, declare_total=noop, pause=noop))

    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        owner = 987130
        cid = await pool.fetchval(
            "INSERT INTO cb_communities(owner_id,tg_chat_id) VALUES($1,$2) RETURNING id",
            owner, -731)
        table = "cb_ai_drafts" if target == "draft" else _table(target)
        eligible = {"listing": "approved", "event": "draft", "kb": "active", "draft": "approved"}[target]
        invalid = (
            {"message_id": 0}, {}, None, [], {"message_id": -7}, {"message_id": True},
            {"message_id": "711"}, {"message_id": 3.5}, {"message_id": 1 << 63},
        )
        for index, payload in enumerate((*invalid, {"message_id": 711})):
            previous = 701 if target in {"listing", "event"} else None
            if target == "draft":
                oid = await pool.fetchval(
                    """INSERT INTO cb_ai_drafts(community_id,kind,title,body,status)
                       VALUES ($1,'post',$2,'Test content','approved') RETURNING id""",
                    cid, f"Receipt {index}")
            else:
                oid = await _new_material(pool, target, cid, f"Receipt {index}", eligible, previous)
            params = {"target": target, "community_id": cid, "id": oid}
            qid = await pool.fetchval(
                """INSERT INTO operation_queue(owner_id,op_type,status,params)
                   VALUES ($1,'community_publish','pending',$2::jsonb) RETURNING id""",
                owner, json.dumps(params))
            result = await op_worker._exec_community_publish(pool, None, qid, owner, params)
            row = await pool.fetchrow(f"SELECT status,tg_message_id FROM {table} WHERE id=$1", oid)
            assert len(attempts) == index + 1 and attempts[-1] == (_first_method(target), -731, 73)
            assert row["status"] == ("active" if target == "kb" else "published")
            if index == len(invalid):
                assert result["status"] == "done" and result["ok"] == 1 and result["message_id"] == 711
                assert row["tg_message_id"] == 711 and progress == [1]
                continue
            assert result["community_publication_unconfirmed"] is True
            assert op_status.classify_final(
                result["status"], result["ok"], done_items=0, total_items=1) == "partial"
            assert "message_id" not in result and progress == []
            assert row["tg_message_id"] == (-1 if target == "kb" else previous)
            second = await op_worker._exec_community_publish(pool, None, qid, owner, params)
            assert second["status"] == "partial" and len(attempts) == index + 1
            assert progress == []


@pytest.mark.asyncio
async def test_deleted_material_cannot_confirm_a_saved_receipt(monkeypatch, migrated_local_dsn):  # noqa: F811
    from services import community_builder as cb, op_status

    async def noop(*_args):
        return None

    async def thread(*_args):
        return True, 73

    monkeypatch.setattr(cb, '_publish_thread', thread)
    calls, progress = [], []
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        owner = 987140
        cid = await pool.fetchval(
            "INSERT INTO cb_communities(owner_id,tg_chat_id) VALUES($1,$2) RETURNING id",
            owner, -741)
        oid = await _new_material(pool, "listing", cid, "Synthetic listing", "approved", None)
        async def count_progress(n):
            progress.append(n)

        class Transport:
            async def call(self, method, **kwargs):
                calls.append((method, kwargs["chat_id"]))
                await pool.execute("DELETE FROM cb_listings WHERE id=$1 AND community_id=$2", oid, cid)
                return {"message_id": 711}

        params = {"target": "listing", "id": oid, "community_id": cid}
        qid = await pool.fetchval(
            """INSERT INTO operation_queue(owner_id,op_type,status,params)
               VALUES ($1,'community_publish','pending',$2::jsonb) RETURNING id""",
            owner, json.dumps(params))
        hooks = cb.Hooks(is_cancelled=noop, progress=count_progress, declare_total=noop, pause=noop)
        result = await cb.run_publish(pool, Transport(), owner_id=owner, params=params, hooks=hooks, op_id=qid)
        assert calls == [("sendMessage", -741)]
        assert result["community_publication_unconfirmed"] is True
        assert op_status.classify_final(result["status"], result["ok"], done_items=0, total_items=1) == "partial"
        assert "нет записи" in result["summary"] and "message_id" not in result
        resubmission = await cb.run_publish(
            pool, Transport(), owner_id=owner, params=params, hooks=hooks, op_id=qid)
        assert resubmission["status"] == "partial"
        assert await pool.fetchval("SELECT 1 FROM cb_listings WHERE id=$1", oid) is None
        assert calls == [("sendMessage", -741)] and progress == []


@pytest.mark.asyncio
@pytest.mark.parametrize("did_commit", [False, True])
async def test_receipt_ack_lost_does_not_confirm_or_clear_claim(monkeypatch, migrated_local_dsn, did_commit):
    from services import community_builder as cb

    async def noop(*_args):
        return None

    async def thread(*_args):
        return True, 73

    monkeypatch.setattr(cb, "_publish_thread", thread)
    calls, progress = [], []
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        owner = 987150 + int(did_commit)
        cid = await pool.fetchval(
            "INSERT INTO cb_communities(owner_id,tg_chat_id) VALUES($1,$2) RETURNING id",
            owner, -751)
        oid = await _new_material(pool, "listing", cid, "Synthetic listing", "approved", None)

        class LostAck:
            def __getattr__(self, name):
                return getattr(pool, name)

            async def execute(self, query, *args):
                if query == "UPDATE cb_listings SET tg_message_id=$2 WHERE id=$1 AND community_id=$3":
                    if did_commit:
                        assert await pool.execute(query, *args) == "UPDATE 1"
                    raise asyncpg.ConnectionDoesNotExistError("synthetic receipt acknowledgement lost")
                return await pool.execute(query, *args)

        class Transport:
            async def call(self, method, **kwargs):
                calls.append((method, kwargs["chat_id"]))
                return {"message_id": 711}

        async def count_progress(n):
            progress.append(n)

        params = {"target": "listing", "id": oid, "community_id": cid}
        qid = await pool.fetchval(
            """INSERT INTO operation_queue(owner_id,op_type,status,params)
               VALUES ($1,'community_publish','pending',$2::jsonb) RETURNING id""",
            owner, json.dumps(params))
        hooks = cb.Hooks(is_cancelled=noop, progress=count_progress, declare_total=noop, pause=noop)
        result = await cb.run_publish(LostAck(), Transport(), owner_id=owner, params=params, hooks=hooks, op_id=qid)
        assert result["status"] == "partial" and result["ok"] == 0
        assert result["community_publication_unconfirmed"] is True
        assert "message_id" not in result and progress == [] and len(calls) == 1
        row = await pool.fetchrow("SELECT status, tg_message_id FROM cb_listings WHERE id=$1", oid)
        assert row["status"] != "approved"
        assert row["tg_message_id"] == (711 if did_commit else None)
        await cb.run_publish(LostAck(), Transport(), owner_id=owner, params=params, hooks=hooks, op_id=qid)
        assert len(calls) == 1 and not progress


# Publication transport ambiguity is never permission to replay.
@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["lost", "gateway", "malformed", "redirect", "refused",
                                   "429_then_ok", "429_cancelled", "429_then_lost"])
async def test_publication_transport_preserves_guard(monkeypatch, migrated_local_dsn, mode):
    from services import bot_api, community_builder as cb
    monkeypatch.setattr(bot_api, "api_url", lambda *_args: "https://fixture.invalid/publication")
    monkeypatch.setattr(bot_api, "_semaphore", None)
    monkeypatch.setattr(bot_api, "_BASE_BACKOFF", 0)
    accepted = (200, {"ok": True, "result": {"message_id": 711}})
    lost = (200, TimeoutError("fixture lost response after acceptance"))
    flood = (429, {"ok": False, "error_code": 429, "parameters": {"retry_after": 3}})
    # The first provider refusal is definite. A rejected/malformed envelope,
    # gateway, redirect or broken acknowledgement is not a refusal.
    scripts = {
        "lost": [lost, accepted],
        "gateway": [(502, {"ok": False, "error_code": 502}), accepted],
        "malformed": [(200, ValueError("fixture invalid JSON")), accepted],
        "redirect": [(307, {"ok": True, "result": {"message_id": 711}}), accepted],
        "refused": [(403, {"ok": False, "error_code": 403, "description": "fixture denied"})],
        "429_then_ok": [flood, accepted],
        "429_cancelled": [flood, accepted],
        "429_then_lost": [flood, lost, accepted],
    }
    replies, sent, pauses, progress = list(scripts[mode]), [], [], []

    class SyntheticSession:
        def post(self, url, **kwargs):
            assert url == "https://fixture.invalid/publication"
            sent.append(kwargs)
            status, report = replies.pop(0)

            class Response:
                async def __aenter__(self):
                    return self

                async def __aexit__(self, *_args):
                    return None

                async def json(self):
                    if isinstance(report, Exception):
                        raise report
                    return report

            response = Response()
            response.status = status
            return response

    async def noop(*_args):
        return None

    async def pause(n):
        pauses.append(n)

    async def cancelled():
        return mode == "429_cancelled"

    async def update(n):
        progress.append(n)

    async def thread(*_args):
        return True, 73

    monkeypatch.setattr(cb, "_publish_thread", thread)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        owner = 987181
        cid = await pool.fetchval(
            "INSERT INTO cb_communities(owner_id,tg_chat_id) VALUES($1,$2) RETURNING id", owner, -781)
        oid = await _new_material(pool, "listing", cid, "Synthetic listing", "approved", None)
        params = {"target": "listing", "id": oid, "community_id": cid}
        qid = await pool.fetchval(
            """INSERT INTO operation_queue(owner_id,op_type,status,params)
               VALUES ($1,'community_publish','pending',$2::jsonb) RETURNING id""",
            owner, json.dumps(params))
        hooks = cb.Hooks(is_cancelled=cancelled, progress=update, declare_total=noop, pause=pause)
        transport = cb.BotApiTelegram(SyntheticSession(), "fixture")

        async def submit():
            return await cb.run_publish(pool, transport, owner_id=owner, params=params, hooks=hooks, op_id=qid)

        result = await submit()
        row = await pool.fetchrow("SELECT status,tg_message_id FROM cb_listings WHERE id=$1", oid)
        if mode == "429_then_ok":
            assert result["status"] == "done" and progress == [1] and row["tg_message_id"] == 711
        elif mode in {"refused", "429_cancelled"}:
            assert result["status"] == "failed" and row["status"] == "approved" and not progress
        else:
            assert result["status"] == "partial" and result["ok"] == 0 and not progress
            assert result["community_publication_unconfirmed"] is True and "message_id" not in result
            assert row["status"] == "published" and row["tg_message_id"] is None
            later = await submit()
            assert later["status"] == "partial" and not progress
        assert len(sent) == (2 if mode in {"429_then_ok", "429_then_lost"} else 1)
        assert pauses == ([4.0] if mode.startswith("429_") else [])
        assert all(s["allow_redirects"] is False and "publication_send" not in s["json"]
                   and "retry_ambiguous" not in s["json"] for s in sent)
