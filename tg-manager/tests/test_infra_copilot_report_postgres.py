"""Read-only infrastructure reporting against an isolated, migrated database."""
from datetime import UTC, datetime, timedelta

import asyncpg
import pytest

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401


@pytest.mark.asyncio
async def test_copilot_separates_weekly_counts_from_causes(migrated_local_dsn):
    from services.infra_copilot import _analyze_operation_patterns

    owner = 921601
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=3) as pool:
        now = datetime.now(UTC)
        day = (now - timedelta(days=1)).replace(minute=0, second=0, microsecond=0)
        await pool.executemany(
            """INSERT INTO operation_queue(owner_id,op_type,status,created_at)
               VALUES($1,'farm_create',$2,$3)""",
            [(owner, status, day) for status in ["failed"] * 4 + ["done"] * 3 + ["cancelled", "pending", "partial"]]
            + [(owner + 1, "failed", day)] * 9,
        )
        ids = await pool.fetch("SELECT id,status FROM operation_queue WHERE owner_id=$1", owner)
        failed_id = next(r["id"] for r in ids if r["status"] == "failed")
        cancelled_id = next(r["id"] for r in ids if r["status"] == "cancelled")
        await pool.executemany(
            """INSERT INTO operation_audit(owner_id,operation_id,action,result,occurred_at)
               VALUES($1,$2,'fixture',$3,$4)""",
            [(owner, None, state, day.replace(hour=3)) for state in ["error"] * 5 + ["success"] * 5]
            + [(owner, failed_id, "failed", day.replace(hour=23))] * 4
            + [(owner, cancelled_id, "failed", day.replace(hour=23))] * 8
            + [(owner, None, state, day.replace(hour=23)) for state in ["success"] + ["skipped"] * 10]
            + [(owner + 1, None, "banned", day.replace(hour=5))] * 8,
        )
        insights = await _analyze_operation_patterns(pool, owner)
    rates = next(i for i in insights if "op_types" in i.data)
    assert rates.data["op_types"][0]["failed_cnt"] == 4
    assert rates.data["op_types"][0]["total_cnt"] == 7
    assert "Причина" in rates.recommendation and "флуд-лимиты" not in rates.recommendation
    hours = next(i for i in insights if "error_hours" in i.data)
    assert hours.data["peak_hour"] == 23 and hours.data["peak_error_rate"] == 80
    assert hours.data["error_hours"] == [{"hour": 23, "errors": 4, "total": 5},
                                        {"hour": 3, "errors": 5, "total": 10}]
    assert "UTC" in hours.explanation and "4 из 5" in hours.explanation
    assert "Паттерн повторяется" not in hours.explanation and "Перенесите" not in hours.recommendation


@pytest.mark.asyncio
async def test_copilot_does_not_treat_labels_and_idle_history_as_readiness(migrated_local_dsn):
    from services.infra_copilot import _analyze_account_patterns, _analyze_capacity_risks, _analyze_memory_performance

    owner = 921602
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=5) as pool:
        base = """INSERT INTO tg_accounts(owner_id,phone,session_str,trust_score,pool,first_name,last_used,cooldown_until,is_active)
                  VALUES($1,$2,'fixture',$3,$4,$5,NOW()-INTERVAL '12 days',
                         CASE WHEN $6::boolean THEN NOW()+INTERVAL '1 day' ELSE NOW()-INTERVAL '1 day' END,$7) RETURNING id"""
        sampled = await pool.fetchval(base, owner, 'fixture-a', 1.0, None, 'Учебный аккаунт', True, True)
        await pool.fetchval(base, owner, 'fixture-b', .5, None, 'Низкая оценка', True, True)
        await pool.fetchval(base, owner, 'fixture-c', .8, '', 'Старый аккаунт', True, True)
        await pool.fetchval(base, owner, 'fixture-d', .4, ' ', 'Четвёртый', False, True)
        foreign = await pool.fetchval(base, owner+1, 'fixture-e', .9, 'other', 'Чужой аккаунт', False, True)
        await pool.execute("""INSERT INTO infra_memory_accounts(account_id,action_type,successes,failures)
                              VALUES($1,'fixture_read',0,20),($1,'fixture_other',1,29),($2,'fixture_read',0,30)""", sampled, foreign)
        observed = await _analyze_account_patterns(pool, owner)
        capacity = await _analyze_capacity_risks(pool, owner)
        memory = await _analyze_memory_performance(pool, owner)
        await pool.execute("UPDATE tg_accounts SET cooldown_until=NOW() WHERE id=$1", foreign)
        tiny_capacity = await _analyze_capacity_risks(pool, owner + 1)

    idle = next(i for i in observed if i.data.get("accounts") and "days_idle" in i.data["accounts"][0])
    assert {r["label"] for r in idle.data["accounts"]} == {"Учебный аккаунт", "Старый аккаунт"}
    assert "не подтверждает" in idle.explanation and "высокой нагрузке" not in idle.recommendation
    waiting = next(i for i in capacity if i.data.get("in_cooldown") == 3)
    assert "таймер" in waiting.explanation and "не доказательство" in waiting.explanation
    assert not any(i.data.get("in_cooldown") is not None for i in tiny_capacity)
    pools = next(i for i in capacity if i.data.get("pool_count") == 1)
    assert pools.data["total"] == 4 and "не назначен" in pools.explanation
    assert "единая точка" not in pools.title
    low = next(i for i in memory if "worst_rate" in i.data)
    assert low.title == "Низкая доля успеха: 2 истории действий"
    assert low.explanation.count("Учебный аккаунт") == 1
    divergence = next(i for i in memory if "mem_rate" in i.data)
    assert divergence.data["mem_rate"] == 0 and divergence.data["total"] == 20
    assert divergence.data["action_type"] == "fixture_read"
    assert "не показывает" in divergence.recommendation and "Чужой аккаунт" not in divergence.explanation
