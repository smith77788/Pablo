"""A denied lease must not change a differently scheduled or held resource."""
import asyncpg
import pytest

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [None, "pause", "approval", "cancel", "operation_owner", "resource_owner",
     "reschedule_due", "resource_state", "reassign", "edit", "backup"],
)
async def test_busy_executor_only_defers_current_owned_snapshot(
    migrated_local_dsn, monkeypatch, change,  # noqa: F811
):
    from services import op_worker, resource_farm_ops as ops

    owner = 87501027
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        rows = await pool.fetch(
            """INSERT INTO farm_resources
                       (owner_id,kind,status,title,creator_acc_id,backup_acc_id,tg_id,
                        next_post_at,alive_checked_at,last_error)
                 SELECT $1,'channel','ready','Synthetic',71,81,id,
                        now()-interval '1h',now(),'prior' FROM generate_series(90,91) AS id
                 RETURNING *""", owner,
        )
        first, second = [r["id"] for r in rows]
        op_id = await pool.fetchval(
            """INSERT INTO operation_queue(owner_id,op_type,status,params)
               VALUES($1,'farm_tend','running','{}') RETURNING id""", owner,
        )
        expected = {r["id"]: r for r in rows}
        leases = []
        async def accounts(_pool, uid, ids, action):
            assert uid == owner and action == "post" and ids in ([71], [81])
            return [] if change == "backup" and ids == [71] else [{"id": ids[0]}]

        async def claim(aid):
            leases.append(aid)
            holds = {
                "pause": "pause_requested=TRUE",
                "approval": "requires_approval=TRUE",
                "cancel": "status='cancelled'",
                "operation_owner": "owner_id=owner_id+1",
            }
            edits = {
                "resource_owner": "owner_id=owner_id+1",
                "reschedule_due": "next_post_at=now()-interval '2 hours'",
                "resource_state": "status='transferred'",
                "reassign": "creator_acc_id=171",
                "edit": "title='edited', updated_at=updated_at+interval '1 minute'",
            }
            if change in holds:
                await pool.execute("UPDATE operation_queue SET " + holds[change] + " WHERE id=$1", op_id)
            if change in edits:
                expected[first] = await pool.fetchrow(
                    "UPDATE farm_resources SET " + edits[change] + " WHERE id=$1 RETURNING *", first,
                )
            return False

        async def no_action(*_args, **_kwargs):
            pytest.fail("no external action or lease release should occur after denial")

        async def no_maintenance(*_args, **_kwargs):
            return None

        monkeypatch.setattr(ops, "_accounts", accounts)
        monkeypatch.setattr(ops, "_post_one", no_action)
        monkeypatch.setattr(ops, "_schedule_ahead", no_action)
        monkeypatch.setattr(ops, "_maintain", no_maintenance)
        monkeypatch.setattr(op_worker, "try_claim_account", claim)
        monkeypatch.setattr(op_worker, "release_accounts", no_action)

        try:
            result = await ops.exec_tend(pool, None, op_id, owner, {})
            assert leases == [81 if change == "backup" else 71]
            assert result["ok"] == 0 and result["tend_blockers"]["lease_denied"] == 2
            assert result["tend_issues"] == []
            for rid in (first, second):
                current = await pool.fetchrow("SELECT * FROM farm_resources WHERE id=$1", rid)
                want = dict(expected[rid])
                if change not in ("pause", "approval", "cancel", "operation_owner") and (
                    rid == second or change in (None, "backup")
                ):
                    assert current["next_post_at"] > want["next_post_at"]
                    want["next_post_at"] = current["next_post_at"]
                assert dict(current) == want
            assert await pool.fetchval(
                "SELECT count(*) FROM farm_post_log WHERE resource_id=ANY($1::bigint[])", [first, second],
            ) == 0
        finally:
            await pool.execute("DELETE FROM farm_resources WHERE id=ANY($1::bigint[])", [first, second])
            await pool.execute("DELETE FROM operation_queue WHERE id=$1", op_id)
