"""A queued health probe must revalidate its own account before using its session."""
import asyncio
import json
from urllib.parse import urlsplit

import asyncpg
import pytest


_CHANGES = [
    "none", "owner", "session", "stop_number", "stop_string", "lease",
    "proxy_disabled", "admin_revoked", "admin_expired", "admin_active",
    "admin_revoked_during_probe", "admin_permanent", "admin_missing", "read_outage",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("change", _CHANGES)
async def test_health_revalidates_each_account_after_previous_probe(monkeypatch, change, migrated_test_dsn):
    # The worker claims the oldest eligible operation across owners. A
    # disposable migrated DB prevents a suite predecessor stealing its slot.
    dsn = migrated_test_dsn
    assert urlsplit(dsn).hostname in {"127.0.0.1", "localhost", "::1"}

    from database import db
    from services import (
        account_health,
        account_health_verdict,
        account_manager,
        op_worker,
    )

    async def nothing(*args, **kwargs):
        return None

    def forbidden(*args, **kwargs):
        pytest.fail("health admission fixture must never contact Telegram")

    monkeypatch.setenv("OP_SHARDED_EXECUTOR", "0")
    monkeypatch.setattr(db, "notify_if_enabled", nothing)
    monkeypatch.setattr(op_worker, "_notify_operation_accepted", nothing)
    monkeypatch.setattr(account_health, "load_from_db", nothing)
    monkeypatch.setattr(account_health, "_persist_health_snapshots", nothing)
    monkeypatch.setattr(account_manager, "_make_client", forbidden)

    owner = 9717241
    async with asyncpg.create_pool(dsn, min_size=1, max_size=4) as pool:
        await pool.execute("ALTER TABLE platform_users ADD COLUMN IF NOT EXISTS settings_json TEXT")
        ids = []
        calls = []
        op_id = proxy = None
        admin_scope = change.startswith("admin_")
        requester = owner + 2 if admin_scope else owner
        unchanged = change in {"none", "admin_active", "admin_permanent"}

        class Witness:
            reads = writes = 0

            def __getattr__(self, key):
                return getattr(pool, key)

            async def fetchrow(self, sql, *args, **kwargs):
                if sql == getattr(op_worker, "_HEALTH_PROBE_CURRENT", None):
                    self.reads += 1
                    if self.reads == 2 and change == "read_outage":
                        raise OSError("fixture health admission unavailable")
                row = await pool.fetchrow(sql, *args, **kwargs)
                if sql == account_health_verdict._SAVE:
                    self.writes += 1
                    if self.writes == 1:
                        # First verdict is already persisted. The second
                        # probe must not use the old grant/proxy snapshot.
                        if change == "admin_revoked":
                            await pool.execute(
                                "DELETE FROM platform_admin_sessions WHERE user_id=$1", requester,
                            )
                        elif change == "admin_expired":
                            await pool.execute(
                                "UPDATE platform_admin_sessions SET expires_at=now()-interval '1 second' WHERE user_id=$1",
                                requester,
                            )
                        elif change == "proxy_disabled":
                            await pool.execute("UPDATE user_proxies SET is_active=FALSE WHERE id=$1", proxy)
                return row

        async def probe(session, *, _acc, check_spambot):
            assert not check_spambot
            account = _acc["id"]
            assert account in ids
            assert session == f"synthetic-late-probe-{ids.index(account)}"
            calls.append(account)
            if change == "proxy_disabled":
                assert _acc["proxy_url"] == "socks5://127.0.0.1:12345"
            if len(calls) == 1:
                # Both accounts share one lane. The other account is admitted
                # in the batch but has not
                # begun. Do not assume any ordering from the DB selection.
                later, = set(ids) - {account}
                if change == "admin_revoked_during_probe":
                    await pool.execute("DELETE FROM platform_admin_sessions WHERE user_id=$1", requester)
                elif change == "owner":
                    await pool.execute("UPDATE tg_accounts SET owner_id=$2 WHERE id=$1", later, owner + 1)
                elif change == "session":
                    await pool.execute("UPDATE tg_accounts SET session_str='synthetic-replaced' WHERE id=$1", later)
                elif change.startswith("stop_"):
                    stopped = later if change == "stop_number" else str(later)
                    await pool.execute(
                        "UPDATE operation_queue SET params=params || $2::jsonb WHERE id=$1",
                        op_id, json.dumps({"stopped_account_ids": [stopped]}),
                    )
                elif change == "lease":
                    await pool.execute(
                        "UPDATE tg_accounts SET op_lease_owner='fixture-other-worker', "
                        "op_lease_until=now()+interval '1 min' WHERE id=$1",
                        later,
                    )
            return {"status": "active", "reason": "synthetic live verdict", "restriction_checked": True,
                    "profile": {"is_premium": True, "has_photo": True}}

        monkeypatch.setattr(account_manager, "check_account_status_full", probe)
        previous_pool = op_worker._db_pool
        op_worker.init_op_worker_pool(pool)
        try:
            params = {"account_ids": ids, "check_spambot": False}
            if admin_scope:
                permanent = change == "admin_permanent"
                monkeypatch.setenv("ADMIN_IDS", str(requester) if permanent else "")
                # Cached temporary membership is realistic after a database revocation.
                from bot.handlers import admin

                monkeypatch.setattr(admin, "_session_admins",
                                    set() if permanent or change == "admin_active" else {requester})
                params["cross_owner"] = True
                if not permanent and change != "admin_missing":
                    await pool.execute(
                        "INSERT INTO platform_admin_sessions(user_id,granted_at,expires_at) "
                        "VALUES($1,now(),now()+interval '1 day')",
                        requester,
                    )
            if change == "proxy_disabled":
                proxy = await pool.fetchval(
                    "INSERT INTO user_proxies(owner_id,proxy_url,is_active) "
                    "VALUES($1,'socks5://127.0.0.1:12345',TRUE) RETURNING id",
                    owner,
                )
            for idx in range(2):
                ids.append(await pool.fetchval(
                    "INSERT INTO tg_accounts(id,owner_id,phone,session_str,first_name,is_active,acc_status,status_reason,proxy_id) "
                    "VALUES($1,$2,$3,$4,$3,TRUE,'fixture_old_verdict','fixture old reason',$5) RETURNING id",
                    2050111000 + 2*_CHANGES.index(change) + idx,
                    owner, f"fixture-late-probe-{idx}", f"synthetic-late-probe-{idx}", proxy,
                ))
            op_id = await pool.fetchval(
                "INSERT INTO operation_queue(owner_id,op_type,status,params,total_items,done_items,label) "
                "VALUES($1,'check_accounts_health','pending',$2::jsonb,2,0,'Synthetic late probe') RETURNING id",
                requester, json.dumps(params),
            )

            witness = Witness()
            await op_worker._process_pending(witness, None, slot_cap=1)
            tasks = [t for t in op_worker._active_op_tasks if t.get_name() == f"op:{op_id}"]
            assert len(tasks) == 1, "isolated health operation must own the test worker slot"
            await asyncio.wait_for(tasks[0], 10)
            receipt = await pool.fetchrow(
                "SELECT status,total_items,done_items,result FROM operation_queue WHERE id=$1", op_id,
            )
            result = json.loads(receipt["result"])
            local = {r["id"]: r for r in await pool.fetch(
                "SELECT id,owner_id,session_str,acc_status,status_reason,is_premium,has_photo "
                "FROM tg_accounts WHERE id=ANY($1::int[])", ids,
            )}
            journal = await pool.fetch(
                "SELECT status,message FROM operation_log WHERE op_id=$1 ORDER BY step_num", op_id,
            )
            if change == "admin_missing":
                assert not calls and not journal
                assert receipt["status"] == "failed" and receipt["done_items"] == 0
                assert all(row["acc_status"] == "fixture_old_verdict" and
                           row["is_premium"] is not True for row in local.values())
                return
            first, *remaining = calls
            later, = set(ids) - {first}
            if change == "admin_revoked_during_probe":
                assert len(calls) == 1
                assert tuple(receipt)[:3] == ("partial", 2, 2)
                assert result["checked"] == 1 and result["superseded"] == 2
                assert all(row["acc_status"] == "fixture_old_verdict" and
                           row["is_premium"] is not True for row in local.values())
                assert [r["status"] for r in journal] == ["skipped", "skipped"]
                assert all("synthetic live verdict" not in row["message"] for row in journal)
                return
            assert local[first]["acc_status"] == "active" and local[first]["is_premium"] is True
            if not unchanged:
                assert remaining == [], "second probe consumed its invalid/stopped admission"
            assert tuple(receipt)[:3] == (
                ("done" if unchanged else "partial"), 2, 1 if change == "read_outage" else 2,
            )
            assert journal[0]["status"] == "ok"
            if unchanged:
                assert remaining == [later]
                assert result["checked"] == 2 and result["superseded"] == 0
                assert result["status_counts"] == {"active": 2}
                assert local[later]["acc_status"] == "active" and local[later]["is_premium"] is True
                assert journal[1]["status"] == "ok"
            else:
                assert result["checked"] == 1
                assert local[later]["acc_status"] == "fixture_old_verdict"
                assert local[later]["status_reason"] == "fixture old reason"
                assert local[later]["is_premium"] is not True and local[later]["has_photo"] is not True
                assert local[later]["owner_id"] == owner + (change == "owner")
                if change == "session":
                    assert local[later]["session_str"] == "synthetic-replaced"
                if change == "read_outage":
                    assert witness.reads == 2
                    assert result["superseded"] == 0
                    assert len(journal) == 1
                    return
                assert result["superseded"] == 1
                assert result["status_counts"] == {"active": 1, "superseded": 1}
                assert journal[1]["status"] == "skipped"
                assert "synthetic live verdict" not in journal[1]["message"]
            assert len(journal) == 2
        finally:
            if op_id is not None:
                await pool.execute("DELETE FROM operation_queue WHERE id=$1", op_id)
            await pool.execute("DELETE FROM tg_accounts WHERE id=ANY($1::int[])", ids)
            if proxy is not None:
                await pool.execute("DELETE FROM user_proxies WHERE id=$1", proxy)
            if admin_scope:
                await pool.execute("DELETE FROM platform_admin_sessions WHERE user_id=$1", requester)
            op_worker.init_op_worker_pool(previous_pool)
