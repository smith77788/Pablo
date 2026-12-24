"""Отложенные публикации на НАСТОЯЩЕМ Postgres: слот до отправки, повтор без дублей.

Ферма (`resource_farm_ops._schedule_ahead`) и автопостинг
(`scheduled_fill.exec_scheduled_fill`) занимают строку поста ДО отправки в
Telegram. Здесь проверяется, что база принимает эти запросы (типы, ON
CONFLICT, массивы), что второй прогон после обрыва не заводит новых постов, а
досылает занятые, и что будущий отложенный пост не засчитывается в готовность
ресурса раньше своего времени.

Запуск — как у tests/test_resource_farm_postgres.py (нужен INFRAGRAM_TEST_DSN).
"""
from __future__ import annotations

import asyncio
import os
import random
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from services import resource_farm as rf
from services import resource_farm_ops as ops
from services import scheduled_fill as sf
from services import tg_scheduled as ts

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

OWNER = 990434
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


@pytest.fixture(scope="module")
def pool():
    import asyncpg

    async def _mk():
        return await asyncpg.create_pool(DSN, min_size=1, max_size=4)

    p = _run(_mk())
    yield p
    _run(p.close())


@pytest.fixture(autouse=True)
def clean(pool):
    async def _clean():
        for t in ("channel_scheduled_posts", "farm_post_log", "farm_resources",
                  "farm_profiles", "managed_channels"):
            await pool.execute(f"DELETE FROM {t} WHERE owner_id=$1", OWNER)
    _run(_clean())


class _FakeTg:
    """schedule_posts: помнит, что «стоит в отложенных», и умеет оборваться."""

    def __init__(self):
        self.pending: dict[datetime, int] = {}
        self.calls = 0
        self.break_after: int | None = None
        self.next_id = 1000

    async def schedule_posts(self, acc, tg_id, items, *, access_hash=0, username="", rng=None):
        self.calls += 1
        sent = []
        for i, (when, _text) in enumerate(sorted(items)):
            key = when.replace(second=0, microsecond=0)
            if key in self.pending:
                sent.append((when, self.pending[key]))
                continue
            if self.break_after is not None and i >= self.break_after:
                return {"outcome": "flood", "seconds": 60, "sent": sent}
            self.next_id += 1
            self.pending[key] = self.next_id
            sent.append((when, self.next_id))
        return {"outcome": "ok", "sent": sent, "skipped_no_room": 0}


async def _seed_farm(pool, schedule_days=7, preset="medium"):
    pid = await pool.fetchval(
        "INSERT INTO farm_profiles(owner_id, name, preset, ai_share, schedule_days) "
        "VALUES($1,'П',$2,0,$3) RETURNING id", OWNER, preset, schedule_days)
    await pool.execute("INSERT INTO farm_templates(owner_id, profile_id, body) VALUES($1,$2,$3)",
                       OWNER, pid, "Пост {один|два} про погоду и прогулки в парке")
    rid = await pool.fetchval(
        """INSERT INTO farm_resources(owner_id, kind, status, title, tg_id, created_at,
                  next_post_at, profile_id)
           VALUES($1,'channel','warming','Канал',8100001,now() - interval '30 days',now(),$2)
           RETURNING id""", OWNER, pid)
    return pid, rid


def test_farm_schedule_ahead_fills_and_rerun_does_not_duplicate(pool, monkeypatch):
    fake = _FakeTg()
    monkeypatch.setattr(ts, "schedule_posts", fake.schedule_posts)
    pid, rid = _run(_seed_farm(pool))
    prof = _run(rf.get_profile(pool, OWNER, pid))
    res = dict(_run(pool.fetchrow("SELECT * FROM farm_resources WHERE id=$1", rid)))
    rng = random.Random(5)
    out = _run(ops._schedule_ahead(pool, OWNER, {"id": 1}, res, prof, rng))
    assert out.startswith("sched:"), out
    n = int(out.split(":")[1])
    assert 5 <= n <= ops._SCHEDULE_BATCH
    rows = _run(pool.fetch("SELECT * FROM farm_post_log WHERE resource_id=$1", rid))
    assert len(rows) == n and all(r["ok"] and r["scheduled"] and r["scheduled_msg_id"] for r in rows)
    assert all(r["posted_at"] == r["slot_at"] for r in rows)
    res2 = dict(_run(pool.fetchrow("SELECT * FROM farm_resources WHERE id=$1", rid)))
    assert res2["posts_total"] == n
    # Следующий заход — когда запас начнёт кончаться, а не через 15 минут.
    assert res2["next_post_at"] > datetime.now(timezone.utc) + timedelta(days=3)
    # Будущие посты в готовность не идут.
    _run(rf.refresh_readiness(pool, OWNER))
    res3 = _run(pool.fetchrow("SELECT last_post_at FROM farm_resources WHERE id=$1", rid))
    assert res3["last_post_at"] is None
    # Запас полон — второй заход ничего не ставит.
    out2 = _run(ops._schedule_ahead(pool, OWNER, {"id": 1}, res2, prof, rng))
    assert out2 == "ahead"
    assert _run(pool.fetchval("SELECT count(*) FROM farm_post_log WHERE resource_id=$1", rid)) == n


def test_farm_schedule_after_break_resends_only_claimed(pool, monkeypatch):
    fake = _FakeTg()
    fake.break_after = 2
    monkeypatch.setattr(ts, "schedule_posts", fake.schedule_posts)
    pid, rid = _run(_seed_farm(pool))
    prof = _run(rf.get_profile(pool, OWNER, pid))
    res = dict(_run(pool.fetchrow("SELECT * FROM farm_resources WHERE id=$1", rid)))
    rng = random.Random(6)
    out = _run(ops._schedule_ahead(pool, OWNER, {"id": 1}, res, prof, rng))
    assert out.startswith("flood")
    claimed = _run(pool.fetchval(
        "SELECT count(*) FROM farm_post_log WHERE resource_id=$1 AND ok IS NULL", rid))
    assert claimed > 0, "занятые на паузе Telegram слоты должны дождаться повтора"
    total_before = _run(pool.fetchval("SELECT count(*) FROM farm_post_log WHERE resource_id=$1", rid))
    fake.break_after = None
    res = dict(_run(pool.fetchrow("SELECT * FROM farm_resources WHERE id=$1", rid)))
    out = _run(ops._schedule_ahead(pool, OWNER, {"id": 1}, res, prof, rng))
    assert out.startswith("sched:")
    assert _run(pool.fetchval(
        "SELECT count(*) FROM farm_post_log WHERE resource_id=$1 AND ok IS NULL", rid)) == 0
    # Каждый пост в Telegram — ровно одна строка журнала.
    ok_rows = _run(pool.fetchval(
        "SELECT count(*) FROM farm_post_log WHERE resource_id=$1 AND ok", rid))
    assert ok_rows == len(fake.pending)
    assert ok_rows >= total_before


def test_readiness_picks_up_scheduled_post_once_it_is_out(pool):
    _pid, rid = _run(_seed_farm(pool))
    past = datetime.now(timezone.utc) - timedelta(hours=3)
    _run(pool.execute(
        "INSERT INTO farm_post_log(resource_id, owner_id, slot_at, posted_at, ok, scheduled) "
        "VALUES($1,$2,$3,$3,TRUE,TRUE), ($1,$2,$4,$4,TRUE,TRUE)",
        rid, OWNER, past, datetime.now(timezone.utc) + timedelta(days=2)))
    _run(rf.refresh_readiness(pool, OWNER))
    last = _run(pool.fetchval("SELECT last_post_at FROM farm_resources WHERE id=$1", rid))
    assert last is not None and abs((last - past).total_seconds()) < 1


@pytest.mark.parametrize(
    "hour, minute, capacity, planned_count, filtered_count",
    [(5, 0, 90, 10, 0), (17, 23, 90, 9, 1), (5, 0, 8, 8, 0), (17, 23, 8, 8, 1)],
    ids=["whole-day", "too-near", "capacity", "time-and-capacity"],
)
def test_scheduled_fill_rerun_of_same_op_does_not_add_posts(
    pool, monkeypatch, hour, minute, capacity, planned_count, filtered_count,
):
    # Keep slots in the future relative to PostgreSQL while controlling the
    # planner's clock and offset inside the same local publication window.
    start = (datetime.now(timezone.utc) + timedelta(days=2)).replace(
        hour=hour, minute=minute, second=0, microsecond=0,
    )

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return start.astimezone(tz) if tz is not None else start.replace(tzinfo=None)

    class LatestSlot(random.Random):
        def uniform(self, low, high):
            return high

    monkeypatch.setattr(sf, "datetime", Clock)
    monkeypatch.setattr(sf, "random", SimpleNamespace(Random=lambda: LatestSlot(42)))
    monkeypatch.setattr(ts, "SAFE_MAX_SCHEDULED", capacity)
    fake = _FakeTg()
    monkeypatch.setattr(ts, "schedule_posts", fake.schedule_posts)
    from services import op_worker

    async def no(*a, **k):
        return False

    async def yes(*a, **k):
        return True

    async def nothing(*a, **k):
        return None

    async def acc(pool_, owner_id, acc_id):
        return {"id": acc_id, "session_str": "x"}

    monkeypatch.setattr(op_worker, "_is_cancelled", no)
    monkeypatch.setattr(op_worker, "try_claim_account", yes)
    monkeypatch.setattr(op_worker, "release_accounts", nothing)
    monkeypatch.setattr(op_worker, "cancellable_pause", nothing)
    monkeypatch.setattr(sf, "_account", acc)
    monkeypatch.setattr(sf, "_blocked", lambda t: False)
    _run(pool.execute(
        "INSERT INTO managed_channels(owner_id, channel_id, title, acc_id) VALUES($1,$2,'К',7)",
        OWNER, 8200001))
    params, errors = sf.validate({"channel_ids": [8200001], "days": 5, "per_day": 2,
                                  "window": [9, 21], "tz_offset": 3, "texts": ["Текст {а|б}"]})
    assert not errors
    fake.break_after = 3
    r1 = _run(sf.exec_scheduled_fill(pool, None, 0, OWNER, params))
    assert r1["scheduled"] == 3
    query = "SELECT id, slot_at, status FROM channel_scheduled_posts WHERE owner_id=$1 ORDER BY slot_at"
    first = _run(pool.fetch(query, OWNER))
    assert len(first) == planned_count
    assert sum(row["status"] == "scheduled" for row in first) == 3
    assert r1["no_room"] == 10 - planned_count - filtered_count
    assert r1["time_filtered"] == filtered_count
    assert ("окну времени" in r1["summary"]) is bool(filtered_count)
    assert ("не влезло под предел Telegram" in r1["summary"]) is bool(r1["no_room"])
    fake.break_after = None
    r2 = _run(sf.exec_scheduled_fill(pool, None, 0, OWNER, params))
    rows = _run(pool.fetch(query, OWNER))
    assert [(r["id"], r["slot_at"]) for r in rows] == [(r["id"], r["slot_at"]) for r in first]
    assert all(r["status"] == "scheduled" for r in rows)
    assert set(fake.pending) == {r["slot_at"].replace(second=0, microsecond=0) for r in first}
    assert r2["scheduled"] == planned_count - 3
    up, total = _run(sf.list_upcoming(pool, OWNER, 8200001, limit=4))
    assert total == planned_count and len(up) == 4 and up[0]["title"] == "К"
