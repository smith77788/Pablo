"""Недоступный резерв Фермы: срок сдвигается один раз и только у неизменённого ресурса.

Причина повторяющихся пустых запусков: создатель и резервный админ не годятся,
срок не сдвигался, и планировщик каждый такт снова видел ту же работу. Здесь
проверяем вместе с атомарной защитой: остановка операции и правка ресурса во
время подбора исполнителя не дают старому снимку отложить ресурс.
Внешних действий нет: исполнителей фикстура не выдаёт.
"""
import asyncpg
import pytest

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401 (pytest fixture)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change", [None, "cancel", "cancel_late", "pause_late", "approval_late",
               "foreign_operation", "reschedule", "replace_backup"])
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
        before = await pool.fetchrow("SELECT * FROM farm_resources WHERE id=$1", oid)
        calls = []
        stopped = False
        replacement = None

        async def cancel():
            await pool.execute("UPDATE operation_queue SET status='cancelled' WHERE id=$1", op_id)

        async def _accounts(_pool, uid, ids, action):
            nonlocal stopped, replacement
            assert uid == owner and action == "post"
            calls.append(tuple(ids))
            if list(ids) == [60]:
                if change == "cancel":
                    stopped = True
                    await cancel()
                elif change == "reschedule":
                    replacement = await pool.fetchval(
                        "UPDATE farm_resources SET next_post_at=now()+interval '3 hours' "
                        "WHERE id=$1 RETURNING next_post_at", oid,
                    )
                elif change == "replace_backup":
                    await pool.execute("UPDATE farm_resources SET backup_acc_id=61 WHERE id=$1", oid)
            return []

        real_why = ops._why_unusable

        async def why_unusable(*args, **kwargs):
            # Остановка ПОСЛЕ явной проверки и до записи: срок защищает сам UPDATE.
            if change == "cancel_late":
                await cancel()
            if change in ("pause_late", "approval_late", "foreign_operation"):
                updates = {
                    "pause_late": "pause_requested=TRUE",
                    "approval_late": "requires_approval=TRUE",
                    "foreign_operation": "owner_id=owner_id+1",
                }
                await pool.execute("UPDATE operation_queue SET " + updates[change] + " WHERE id=$1", op_id)
            return await real_why(*args, **kwargs)

        async def is_cancelled(*_args):
            return stopped

        async def no_action(*_args, **_kwargs):
            pytest.fail("the fixture never has an authorized executor")

        async def no_maintenance(*_args, **_kwargs):
            return None

        monkeypatch.setattr(ops, "_accounts", _accounts)
        monkeypatch.setattr(ops, "_why_unusable", why_unusable)
        monkeypatch.setattr(ops, "_post_one", no_action)
        monkeypatch.setattr(ops, "_maintain", no_maintenance)
        monkeypatch.setattr(op_worker, "_is_cancelled", is_cancelled)
        monkeypatch.setattr(op_worker, "try_claim_account", no_action)
        try:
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
            elif change in ("cancel_late", "pause_late", "approval_late", "foreign_operation"):
                # No deferral or receipt from an operation no longer allowed to write.
                assert await pool.fetchrow("SELECT * FROM farm_resources WHERE id=$1", oid) == before
                assert result.get("tend_issues", []) == []
            elif change == "reschedule":
                assert row["next_post_at"] == replacement and row["last_error"] is None
                assert result["tend_issues"] == []
            elif change == "replace_backup":
                assert row["backup_acc_id"] == 61
                assert row["next_post_at"] == resource["next_post_at"] and row["last_error"] is None
                assert result["tend_issues"] == []
            else:
                # Ошибка не скрыта: блокер посчитан, причина записана и видна.
                assert result["tend_blockers"]["executor_unavailable"] == 1
                assert len(result["tend_issues"]) == 1
                assert row["last_error"].startswith("Некем публиковать: создатель:")
                assert "резерв:" in row["last_error"]
                assert row["next_post_at"] > resource["next_post_at"]
                assert not await runner._has_tend_work(pool, owner)
        finally:
            await pool.execute("DELETE FROM farm_resources WHERE id=$1", oid)
            await pool.execute("DELETE FROM operation_queue WHERE id=$1", op_id)
