"""Defensive health operation receipt via real local verdict SQL; no external traffic."""
import asyncio
import json

import asyncpg
import pytest

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case, expected",
    [
        ("pre_rejected", (1, 1, 0, 2)),
        ("post_superseded", (1, 0, 0, 1)),
        ("lost_ack", (1, 0, 0, 0)),
        ("raised", (1, 0, 1, 0)),
        ("unknown", (1, 0, 0, 0)),
        ("no_session", (1, 0, 0, 0)),
        ("busy", (0, 0, 0, 0)),
        ("restriction", (1, 1, 0, 0)),
        ("cooldown", (1, 1, 0, 0)),
        ("admission_unavailable", (1, 0, 0, 0)),
        ("attempt_ended", (1, 0, 0, None)),
        ("success_then_admission_unavailable", (1, 1, 0, 0)),
        ("cancelled", (0, None, None, None)),
    ],
)
async def test_health_success_counts_only_confirmed_observations(
    migrated_local_dsn, monkeypatch, case, expected,
):
    from services import account_health, account_health_verdict as store
    from services import account_manager as am, op_worker as w

    owner = 9762323
    calls = []

    def no_telegram(*args, **kwargs):
        pytest.fail("synthetic health check must not open a client")

    monkeypatch.setattr(am, "_make_client", no_telegram)
    monkeypatch.setattr(account_health, "load_from_db", lambda *a, **k: asyncio.sleep(0))
    monkeypatch.setattr(w, "_health_check_parallel", lambda: 1)
    multiple = case in {
        "admission_unavailable", "attempt_ended", "success_then_admission_unavailable",
    }

    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        ids = []
        for i in range(3 if case == "pre_rejected" else 2 if multiple else 1):
            ids.append(await pool.fetchval(
                """INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,
                                            op_lease_owner,op_lease_until)
                   VALUES($1,$2,'synthetic-session',true,$3,now()+interval '1 hour')
                   RETURNING id""",
                owner, f"synthetic-{i}", w._WORKER_ID,
            ))
        params = {"account_ids": ids, "check_spambot": False}
        q = await pool.fetchrow(
            """INSERT INTO operation_queue(owner_id,op_type,status,params,claimed_by,
                                           started_at,total_items,done_items)
               VALUES($1,'check_accounts_health','running',$2::jsonb,$3,clock_timestamp(),$4,0)
               RETURNING id,started_at""",
            owner, json.dumps(params), w._WORKER_ID, len(ids),
        )
        oid = q["id"]

        async def claim(op_id, accounts, uid):
            assert op_id == oid and uid == owner
            if case == "pre_rejected":
                await pool.execute(
                    "UPDATE tg_accounts SET session_str='synthetic-next' WHERE id=ANY($1::int[])",
                    ids[:2],
                )
            return accounts

        async def probe(*a, _acc, **k):
            aid = _acc["id"]
            calls.append(aid)
            if case == "post_superseded":
                await pool.execute("UPDATE tg_accounts SET session_str='synthetic-next' WHERE id=$1", aid)
            if case == "raised":
                raise RuntimeError("fixture: checker failure")
            if case == "unknown":
                return {"status": "unknown", "restriction_checked": False}
            if case == "no_session":
                return {"status": "no_session"}
            if case == "busy":
                return {"status": "active", "session_busy": True}
            if case == "restriction":
                return {"status": "spamblock", "spamblock_kind": "temp"}
            if case == "cooldown":
                return {"status": "cooldown"}
            return {"status": "active", "restriction_checked": False}

        real_persist = store.persist

        async def persist(*a, **kw):
            result = await real_persist(*a, **kw)
            if case in {"lost_ack", "admission_unavailable", "attempt_ended"}:
                assert result.outcome == "current"
                raise TimeoutError("fixture: committed, acknowledgement lost")
            return result

        class ProbeGate:
            def __getattr__(self, name):
                return getattr(pool, name)

            async def fetchrow(self, query, *args, **kwargs):
                if query == w._HEALTH_PROBE_CURRENT:
                    if case == "cancelled":
                        await pool.execute("UPDATE operation_queue SET status='cancelled' WHERE id=$1", oid)
                    if calls and case in {"admission_unavailable", "success_then_admission_unavailable"}:
                        raise TimeoutError("fixture: next admission unavailable")
                    if calls and case == "attempt_ended":
                        await pool.execute(
                            "UPDATE operation_queue SET claimed_by='fixture-successor' WHERE id=$1", oid,
                        )
                return await pool.fetchrow(query, *args, **kwargs)

        monkeypatch.setattr(w, "_claim_available_accounts", claim)
        monkeypatch.setattr(am, "check_account_status_full", probe)
        monkeypatch.setattr(store, "persist", persist)
        r = await w._exec_check_accounts_health(
            ProbeGate(), None, oid, owner, params, claimed_at=q["started_at"],
        )
        keys = ("checked", "ok", "failed", "superseded")
        assert tuple(r.get(k) for k in keys) == expected, r
        journal = await pool.fetch("SELECT status FROM operation_log WHERE op_id=$1", oid)
        if case == "pre_rejected":
            assert calls == ids[2:] and [x["status"] for x in journal] == ["ok"]
            assert r["status"] == "partial"
        if case in {"lost_ack", "admission_unavailable", "attempt_ended"}:
            assert [x["status"] for x in journal] == ["ok"] and len(calls) == 1
            assert r["status"] == "partial"
        if case in {"unknown", "no_session"}:
            assert r["status_counts"] == {case: 1}
            assert [x["status"] for x in journal] == ["error"] and r["status"] == "partial"
        if case in {"restriction", "cooldown"}:
            assert r["status_counts"] == {("spamblock" if case == "restriction" else "cooldown"): 1}
        if case == "cancelled":
            assert r["status"] == "cancelled" and not calls and not journal
