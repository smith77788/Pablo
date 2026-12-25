"""Ферма ведёт одну операцию на работу, а не новую на каждый проход.

Жалоба владельца 25.12.2026: «ферма отлёжки до сих пор спамит сотнями операций
ежедневно. Сделай одной операцией».
"""
import json
import shutil
import subprocess

import asyncpg
import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import (farm_standing_op, mini_app_api, mini_app_operations, operation_bus,
                      resource_farm_runner as runner)
from services.mini_app_auth import make_token
from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401
from tests.miniapp_source import js_function

OWNER, TOKEN = 993411, "1:fixture-farm-standing"


@pytest_asyncio.fixture
async def pool(migrated_local_dsn, monkeypatch):  # noqa: F811
    async def allow(*_a, **_k):
        return False

    monkeypatch.setattr(operation_bus, "_enforce_min_plan", allow)
    monkeypatch.setattr(operation_bus, "_enforce_immunity", allow)
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: TOKEN)
    async with asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=5) as p:
        yield p


async def _submit(pool, op_type="farm_tend", params=None, **kw):
    return await operation_bus.submit(pool, OWNER, op_type, params or {"scheduled": True},
                                      label="Ферма: отлёжка", **kw)


async def _close(pool, op_id, status="done", ago_min=20):
    """Проход закончился ``ago_min`` минут назад."""
    await pool.execute(
        "UPDATE operation_queue SET status=$2, started_at=now(), result='{\"ok\":1}', done_items=3, "
        "error_msg='x', retry_count=1, claimed_by='w', "
        "created_at=now()-make_interval(mins => $3 + 1), "
        "finished_at=now()-make_interval(mins => $3) WHERE id=$1", op_id, status, ago_min)


async def _ids(pool):
    return [r["id"] for r in await pool.fetch(
        "SELECT id FROM operation_queue WHERE owner_id=$1 ORDER BY id", OWNER)]


@pytest.mark.asyncio
async def test_a_day_of_ticks_is_one_operation(pool):
    first = await _submit(pool)
    for status in ("done", "partial", "failed", "done"):
        await _close(pool, first, status)
        assert await _submit(pool) == first
    assert await _ids(pool) == [first]
    row = await pool.fetchrow("SELECT * FROM operation_queue WHERE id=$1", first)
    assert row["status"] == "pending"
    assert row["done_items"] == 0 and row["retry_count"] == 0
    assert all(row[c] is None for c in ("result", "finished_at", "started_at", "error_msg", "claimed_by"))


@pytest.mark.asyncio
async def test_the_scheduler_itself_continues_the_same_operation(pool):
    """Сквозной путь: два такта диспетчера с настоящей постановкой."""
    await pool.execute(
        "INSERT INTO farm_resources(owner_id,kind,status,title,tg_id,next_post_at,alive_checked_at) "
        "VALUES($1,'channel','warming','t',5,now()-interval '1 minute',now())", OWNER)
    assert (await runner.run_once(pool))["tend"] == 1
    (op,) = await _ids(pool)
    assert (await runner.run_once(pool))["tend"] == 0
    await _close(pool, op)
    assert (await runner.run_once(pool))["tend"] == 1
    assert await _ids(pool) == [op]


@pytest.mark.asyncio
async def test_the_owners_check_uses_the_same_operation(pool):
    op = await _submit(pool)
    assert await _submit(pool, params={"asked": True}) == op, "проход идёт — второй не заводим"
    await _close(pool, op)
    assert await _submit(pool, params={"asked": True}) == op
    params = json.loads(await pool.fetchval("SELECT params FROM operation_queue WHERE id=$1", op))
    assert params == {"asked": True}, "запрошенный проход отчитывается, как ручной"


@pytest.mark.asyncio
async def test_jobs_and_orders_keep_separate_operations(pool):
    made = {}
    for op_type, key in (("farm_create", "job_id"), ("farm_transfer", "order_id")):
        for n in (1, 2):
            made[op_type, n] = await _submit(pool, op_type, {key: n, "scheduled": True})
    assert len(set(made.values())) == 4
    for (op_type, n), op in made.items():
        await _close(pool, op)
        key = farm_standing_op.KEYS[op_type]
        assert await _submit(pool, op_type, {key: n, "scheduled": True}) == op
    assert len(await _ids(pool)) == 4


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["cancelled", "just_closed", "receipt_pending"])
async def test_what_must_not_be_reopened(pool, state):
    old = await _submit(pool)
    await _close(pool, old, "cancelled" if state == "cancelled" else "done",
                 0 if state == "just_closed" else 20)
    if state == "receipt_pending":
        await pool.execute("UPDATE operation_queue SET dead_letter_receipt_due_at=now() WHERE id=$1", old)
    before = await pool.fetchrow("SELECT status, finished_at FROM operation_queue WHERE id=$1", old)
    if state == "just_closed":
        assert await farm_standing_op.busy(pool, OWNER, "farm_tend")
        assert (await _submit(pool, params={"asked": True})) != old
    else:
        assert await _submit(pool) != old
    assert await pool.fetchrow("SELECT status, finished_at FROM operation_queue WHERE id=$1", old) == before


@pytest.mark.asyncio
async def test_a_retry_never_takes_over_the_standing_operation(pool):
    op = await _submit(pool)
    await _close(pool, op)
    retry = await _submit(pool, params={"scheduled": True, "retry_of_op": op})
    assert retry != op
    assert await _submit(pool) == retry, "повтор в работе — рядом второй проход не ставим"


@pytest.mark.asyncio
async def test_journal_keeps_a_week_and_is_trimmed(pool):
    op = await _submit(pool)
    for days, target in ((8, "old"), (1, "fresh")):
        await pool.execute(
            "INSERT INTO operation_log(op_id,step_num,target,status,created_at) "
            "VALUES($1,1,$2,'ok',now()-make_interval(days => $3))", op, target, days)
    await _close(pool, op)
    await _submit(pool)
    assert [r["target"] for r in await pool.fetch(
        "SELECT target FROM operation_log WHERE op_id=$1", op)] == ["fresh"]


@pytest.mark.asyncio
async def test_the_list_shows_one_row_per_farm_job(pool):
    async def add(op_type, params, status, mins, owner=OWNER):
        return await pool.fetchval(
            "INSERT INTO operation_queue(owner_id,op_type,status,params,created_at,finished_at) "
            "VALUES($1,$2,$3,$4::jsonb,now()-make_interval(mins => $5),now()) RETURNING id",
            owner, op_type, status, json.dumps(params), mins)

    plain = {"scheduled": True}
    for i in range(40):  # история до единой операции, как на снимке владельца
        await add("farm_tend", {**plain, "tick": str(i)}, "failed" if i == 7 else "done", 100 + i)
    latest = await add("farm_tend", plain, "done", 10)
    await add("farm_tend", plain, "done", 1, owner=OWNER + 1)
    await add("farm_create", {"job_id": 1, **plain}, "done", 50)
    create1 = await add("farm_create", {"job_id": 1, **plain}, "done", 40)
    create2 = await add("farm_create", {"job_id": 2, **plain}, "done", 60)
    retry = await add("farm_tend", {"retry_of_op": latest}, "failed", 90)
    other = await add("mass_publish", {}, "done", 70)
    rid = await pool.fetchval(
        "INSERT INTO farm_resources(owner_id,kind,status,title,tg_id) "
        "VALUES($1,'channel','warming','t',5) RETURNING id", OWNER)
    for i, source in enumerate(("ai", "ai", "heartbeat")):
        await pool.execute(
            "INSERT INTO farm_post_log(resource_id,owner_id,slot_at,ok,posted_at,source) "
            "VALUES($1,$2,now()-make_interval(mins => $3),TRUE,now()-interval '1 hour',$4)",
            rid, OWNER, i, source)

    app = web.Application()
    mini_app_operations.setup_routes(app, pool)
    async with TestClient(TestServer(app)) as client:
        async def get(query=""):
            resp = await client.get("/api/miniapp/operations" + query, headers={
                "Authorization": "Bearer " + make_token(OWNER, TOKEN)})
            assert resp.status == 200
            return await resp.json()

        data = await get()
        assert {o["id"] for o in data["operations"]} == {latest, create1, create2, retry, other}
        assert data["total"] == 5 and sum(data["counts"].values()) == 5
        row = next(o for o in data["operations"] if o["id"] == latest)
        assert row["farm_day"] == {"posts": 2, "bot_checks": 1}
        assert (await get("?op_type=farm_tend"))["total"] == 42, "история видна по фильтру типа"


@pytest.mark.skipif(not shutil.which("node"), reason="нет node")
def test_the_row_says_what_the_farm_did():
    script = js_function("_opFarmBadge") + js_function("_opFarmLine") + r"""
const assert=require('node:assert/strict');
const esc=String, num=String, dt=()=>'25.12, 16:20';
const o={op_type:'farm_tend',lifecycle:'done',finished_at:'x',farm_day:{posts:12,bot_checks:3}};
assert.equal(_opFarmBadge(o)[1],'🌾 По расписанию');
assert.equal(_opFarmLine(o),'Последний проход: 25.12, 16:20 · за сутки публикаций: 12, проверок ботов: 3');
assert.equal(_opFarmBadge({...o,lifecycle:'failed'}),null);
assert.equal(_opFarmBadge({lifecycle:'done'}),null);
assert.equal(_opFarmLine({lifecycle:'done'}),'');
"""
    done = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=20)
    assert done.returncode == 0, done.stderr


@pytest.mark.asyncio
async def test_a_cancelled_operation_is_never_written_back(pool):
    """Сама запись смотрит на статус: отмену не поднимает и о потере не молчит."""
    from services import operation_bus
    op = await _submit(pool)
    await _close(pool, op, "cancelled")
    with pytest.raises(RuntimeError):
        await operation_bus._reopen_farm_operation(pool, op, "{}", "Ферма")
    assert await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1", op) == "cancelled"
