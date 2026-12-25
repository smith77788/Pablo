"""Real disposable PostgreSQL and synthetic transport, never Telegram."""
import asyncio
import os
from types import SimpleNamespace

import pytest
import asyncpg

from services import notify_topics as T

pytestmark = pytest.mark.skipif(not os.getenv("INFRAGRAM_TEST_DSN"),
                                reason="disposable PostgreSQL needed")
OWNER = 998731
KEY = "c:stats"


async def seed(pool, texts):
    await pool.execute("DELETE FROM notification_topic_held WHERE owner_id=$1", OWNER)
    await pool.executemany(
        "INSERT INTO notification_topic_held(owner_id,chat_id,topic_key,pref,text) VALUES($1,$1,$2,'reports',$3)",
        [(OWNER, KEY, t) for t in texts])
    T.invalidate(OWNER)


async def held(pool):
    return [r["text"] for r in await pool.fetch(
        "SELECT text FROM notification_topic_held WHERE owner_id=$1 ORDER BY id", OWNER)]


@pytest.mark.asyncio
async def test_multipart_acknowledgement_loss_never_replays_a_part():
    first, second = "first-fixture " + "a" * 2400, "second-fixture " + "b" * 2400
    async with asyncpg.create_pool(os.environ["INFRAGRAM_TEST_DSN"], min_size=1) as pool:
        await seed(pool, [first, second])
        calls = []
        class Bot:
            async def send_message(self, chat_id, text, **kwargs):
                assert chat_id == OWNER
                calls.append(text)
                if len(calls) == 2:
                    # Telegram might already have accepted the second part.
                    raise TimeoutError("synthetic lost acknowledgement")
                return SimpleNamespace(message_id=len(calls))
        try:
            assert await T.flush_due(pool, Bot(), every_s=0) == 0
            # First part was positively acknowledged. Second is retained
            # without guessing or trying the same message again.
            assert await held(pool) == [second]
            assert await T.flush_due(pool, Bot(), every_s=0) == 0
            assert len(calls) == 2
        finally:
            await seed(pool, [])


@pytest.mark.asyncio
async def test_failed_delivery_is_not_counted_or_deleted():
    text = "synthetic rejected digest"
    async with asyncpg.create_pool(os.environ["INFRAGRAM_TEST_DSN"], min_size=1) as pool:
        await seed(pool, [text])
        calls = []
        class Bot:
            async def send_message(self, chat_id, body, **kwargs):
                calls.append(body)
                raise RuntimeError("synthetic rejection")
        try:
            assert await T.flush_due(pool, Bot(), every_s=0) == 0
            assert await held(pool) == [text]
            assert await T.flush_due(pool, Bot(), every_s=0) == 0
            assert len(calls) == 1
        finally:
            await seed(pool, [])


@pytest.mark.asyncio
async def test_concurrent_dispatchers_cannot_send_same_held_rows():
    async with asyncpg.create_pool(os.environ["INFRAGRAM_TEST_DSN"], min_size=1) as pool:
        await seed(pool, ["synthetic concurrent digest"])
        entered, release = asyncio.Event(), asyncio.Event()
        calls = []
        class Bot:
            async def send_message(self, chat_id, text, **kwargs):
                calls.append(text)
                if len(calls) == 1:
                    entered.set()
                    await release.wait()
                return SimpleNamespace(message_id=len(calls))
        task = asyncio.create_task(T.flush_due(pool, Bot(), every_s=0))
        try:
            await asyncio.wait_for(entered.wait(), 3)
            second = await asyncio.wait_for(T.flush_due(pool, Bot(), every_s=0), 3)
            release.set()
            first = await asyncio.wait_for(task, 3)
            assert (first, second) == (1, 0)
            assert len(calls) == 1 and not await held(pool)
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)
            await seed(pool, [])


@pytest.mark.asyncio
async def test_missing_telegram_message_id_is_not_a_delivery_receipt():
    async with asyncpg.create_pool(os.environ["INFRAGRAM_TEST_DSN"], min_size=1) as pool:
        await seed(pool, ["synthetic missing proof"])
        calls = []
        class Bot:
            async def send_message(self, chat_id, text, **kwargs):
                calls.append(text)
                return SimpleNamespace(message_id=0)
        try:
            assert await T.flush_due(pool, Bot(), every_s=0) == 0
            assert await held(pool) == ["synthetic missing proof"]
            assert await T.flush_due(pool, Bot(), every_s=0) == 0
            assert len(calls) == 1
        finally:
            await seed(pool, [])


@pytest.mark.asyncio
async def test_claim_commit_unknown_is_not_a_permission_to_send(monkeypatch):
    async with asyncpg.create_pool(os.environ["INFRAGRAM_TEST_DSN"], min_size=1) as pool:
        await seed(pool, ["synthetic claim result lost"])
        actual = T._claim_held_part
        async def lost_ack(*args):
            assert await actual(*args)
            raise TimeoutError("synthetic DB commit acknowledgement lost")
        monkeypatch.setattr(T, "_claim_held_part", lost_ack)
        class Bot:
            async def send_message(self, *args, **kwargs):
                raise AssertionError("no send after uncertain admission")
        try:
            with pytest.raises(TimeoutError):
                await T.flush_due(pool, Bot(), every_s=0)
            assert await T.held_unconfirmed_count(pool, OWNER) == 1
            monkeypatch.setattr(T, "_claim_held_part", actual)
            assert await T.flush_due(pool, Bot(), every_s=0) == 0
        finally:
            await seed(pool, [])


@pytest.mark.asyncio
async def test_cancelled_inflight_delivery_stays_unresolved():
    async with asyncpg.create_pool(os.environ["INFRAGRAM_TEST_DSN"], min_size=1) as pool:
        await seed(pool, ["synthetic cancellation"])
        entered = asyncio.Event()
        calls = []
        class Bot:
            async def send_message(self, chat_id, text, **kwargs):
                calls.append(text)
                entered.set()
                await asyncio.Event().wait()
        task = asyncio.create_task(T.flush_due(pool, Bot(), every_s=0))
        try:
            await asyncio.wait_for(entered.wait(), 3)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            assert await T.held_unconfirmed_count(pool, OWNER) == 1
            assert await T.flush_due(pool, Bot(), every_s=0) == 0
            assert len(calls) == 1
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await seed(pool, [])


@pytest.mark.asyncio
async def test_failed_receipt_persistence_cannot_trigger_repeat(monkeypatch):
    async with asyncpg.create_pool(os.environ["INFRAGRAM_TEST_DSN"], min_size=1) as pool:
        await seed(pool, ["synthetic storage acknowledgement"])
        calls = []
        class Bot:
            async def send_message(self, chat_id, text, **kwargs):
                calls.append(text)
                return SimpleNamespace(message_id=123)
        actual = T._finish_held_part
        async def broken(*args):
            raise TimeoutError("synthetic result storage failure")
        monkeypatch.setattr(T, "_finish_held_part", broken)
        try:
            assert await T.flush_due(pool, Bot(), every_s=0) == 0
            assert await T.held_unconfirmed_count(pool, OWNER) == 1
            monkeypatch.setattr(T, "_finish_held_part", actual)
            assert await T.flush_due(pool, Bot(), every_s=0) == 0
            assert len(calls) == 1
        finally:
            await seed(pool, [])


@pytest.mark.asyncio
async def test_unknown_group_error_does_not_fall_back_to_other_audience(monkeypatch):
    async with asyncpg.create_pool(os.environ["INFRAGRAM_TEST_DSN"], min_size=1) as pool:
        await seed(pool, ["synthetic group response unknown"])
        calls = []
        group = -100998731
        async def target(*args):
            return T.Target(chat_id=group, thread_id=4, mode="group")
        monkeypatch.setattr(T, "_held_target", target)
        class Bot:
            async def send_message(self, chat_id, text, **kwargs):
                calls.append(chat_id)
                raise RuntimeError("synthetic unexpected transport failure")
        try:
            assert await T.flush_due(pool, Bot(), every_s=0) == 0
            assert calls == [group]
            assert await T.held_unconfirmed_count(pool, OWNER) == 1
        finally:
            await seed(pool, [])


@pytest.mark.parametrize("message", [
    SimpleNamespace(message_id=True), SimpleNamespace(message_id="123"),
    SimpleNamespace(message_id=None), SimpleNamespace(message_id=0),
    SimpleNamespace(message_id=123, chat=SimpleNamespace(id=OWNER + 1)),
    SimpleNamespace(message_id=123, message_thread_id=12),
])
def test_invalid_receipt_shape_never_counts(message):
    assert not T._held_ack(message, OWNER)


def test_group_parts_are_nonempty_and_never_split_row_identity():
    rows = [(1, "&" * 12000), (2, "b" * 2400), (3, "c" * 2400)]
    parts = T._digest_batches(rows)
    assert [i for ids, _ in parts for i in ids] == [1, 2, 3]
    assert all(ids and len(part) <= 3800 for ids, part in parts)
    assert T._held_ack(SimpleNamespace(message_id=123, chat=SimpleNamespace(id=OWNER)), OWNER)


@pytest.mark.asyncio
async def test_legacy_migration_never_marks_unverified_rows_pending():
    from pathlib import Path
    sql = (Path(__file__).resolve().parents[1] / "schema_v641_notification_digest_receipts.sql").read_text()
    conn = await asyncpg.connect(os.environ["INFRAGRAM_TEST_DSN"])
    try:
        async with conn.transaction():
            await conn.execute("CREATE TEMP TABLE notification_topic_held "
                               "(id bigint PRIMARY KEY, owner_id bigint, chat_id bigint, topic_key text, "
                               "created_at timestamptz DEFAULT now()) ON COMMIT DROP")
            await conn.execute("INSERT INTO notification_topic_held(id,owner_id) VALUES(1,$1)", OWNER)
            await conn.execute(sql)
            await conn.execute("INSERT INTO notification_topic_held(id,owner_id) VALUES(2,$1)", OWNER)
            await conn.execute(sql)
            states = await conn.fetch("SELECT id,delivery_state,attempted_at FROM notification_topic_held ORDER BY id")
            assert [(r["id"], r["delivery_state"], r["attempted_at"]) for r in states] == [
                (1, "unknown", None), (2, "pending", None)]
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_unconfirmed_aggregate_is_scoped_and_failure_is_unknown():
    async with asyncpg.create_pool(os.environ["INFRAGRAM_TEST_DSN"], min_size=1) as pool:
        await seed(pool, ["synthetic owner"])
        try:
            await pool.execute("UPDATE notification_topic_held SET delivery_state='unknown' WHERE owner_id=$1", OWNER)
            assert await T.held_unconfirmed_count(pool, OWNER) == 1
            assert await T.held_unconfirmed_count(pool, OWNER + 1) == 0
            class Broken:
                async def fetchval(self, *args):
                    raise RuntimeError("synthetic DB read failure")
            assert await T.held_unconfirmed_count(Broken(), OWNER) is None
        finally:
            await seed(pool, [])


@pytest.mark.asyncio
async def test_missing_setting_never_returns_mode_write_success():
    async with asyncpg.create_pool(os.environ["INFRAGRAM_TEST_DSN"], min_size=1) as pool:
        # The new configuration may have been removed since the UI read.
        await pool.execute("DELETE FROM notification_topic_settings WHERE owner_id=$1", OWNER)
        assert not await T.set_topic_mode(pool, OWNER, KEY, "batch")
        assert not await T.set_topic_mode(pool, OWNER, KEY, "loud")
