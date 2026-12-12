"""Unavailable assigned backup must not leave a scheduled slot immediately due."""
import asyncpg
import pytest

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401 (pytest fixture)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [None, "cancel", "reschedule", "replace_backup"])
async def test_unavailable_backup_settles_only_unchanged_slot(
    migrated_local_dsn, monkeypatch, change,  # noqa: F811 (pytest fixture)
):
    from services import op_worker, resource_farm_ops as ops, resource_farm_runner as runner

    owner = 80960302
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=4) as pool:
        resource = await pool.fetchrow(
            """INSERT INTO farm_resources (
                   owner_id,kind,status,title,creator_acc_id,backup_acc_id,tg_id,
                   next_post_at,alive_checked_at
               ) VALUES ($1,'channel','ready','Synthetic',50,60,70,
                         now()-interval '5 minutes',now()) RETURNING id, next_post_at""", owner,
        )
        oid = resource["id"]
        op_id = await pool.fetchval(
            "INSERT INTO operation_queue(owner_id,op_type,status,params) "
            "VALUES($1,'farm_tend','running','{}') RETURNING id", owner,
        )
        calls = []
        stopped = False
        replacement = None

        async def _accounts(_pool, uid, ids, action):
            nonlocal stopped, replacement
            assert uid == owner and action == "post"
            calls.append(tuple(ids))
            if list(ids) == [60]:
                if change == "cancel":
                    stopped = True
                    await pool.execute(
                        "UPDATE operation_queue SET status='cancelled' WHERE id=$1", op_id,
                    )
                elif change == "reschedule":
                    replacement = await pool.fetchval(
                        "UPDATE farm_resources SET next_post_at=now()+interval '3 hours' "
                        "WHERE id=$1 RETURNING next_post_at", oid,
                    )
                elif change == "replace_backup":
                    await pool.execute("UPDATE farm_resources SET backup_acc_id=61 WHERE id=$1", oid)
            return []

        async def is_cancelled(*_args):
            return stopped

        async def no_action(*_args, **_kwargs):
            pytest.fail("the fixture never has an authorized executor")

        async def no_maintenance(*_args, **_kwargs):
            return None

        monkeypatch.setattr(ops, "_accounts", _accounts)
        monkeypatch.setattr(ops, "_post_one", no_action)
        monkeypatch.setattr(ops, "_maintain", no_maintenance)
        monkeypatch.setattr(op_worker, "_is_cancelled", is_cancelled)
        monkeypatch.setattr(op_worker, "try_claim_account", no_action)
        assert await runner._has_tend_work(pool, owner) is True
        result = await ops.exec_tend(pool, None, op_id, owner, {"scheduled": True})
        assert calls == [(50,), (60,)]
        assert result["ok"] == 0 and result["post_fail"] == 0
        row = await pool.fetchrow(
            "SELECT next_post_at, last_error, backup_acc_id FROM farm_resources WHERE id=$1", oid,
        )
        if change == "cancel":
            assert result["status"] == "cancelled"
            assert row["next_post_at"] == resource["next_post_at"] and row["last_error"] is None
        elif change == "reschedule":
            assert row["next_post_at"] == replacement and row["last_error"] is None
        elif change == "replace_backup":
            assert row["backup_acc_id"] == 61
            assert row["next_post_at"] == resource["next_post_at"] and row["last_error"] is None
        else:
            assert result["tend_blockers"]["executor_unavailable"] == 1
            assert not await runner._has_tend_work(pool, owner)
            assert row["last_error"] == "Создатель и резервный администратор недоступны"
