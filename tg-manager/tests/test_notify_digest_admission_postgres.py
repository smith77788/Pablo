"""Lost digest admission acknowledgements: isolated PostgreSQL, no Telegram."""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
import os

import asyncpg
import pytest

from services import notify_topics as T, notify_outbox as O

pytestmark = pytest.mark.skipif(not os.getenv("INFRAGRAM_TEST_DSN"), reason="isolated PostgreSQL needed")
OWNER = 998738
TARGET = T.Target(chat_id=OWNER, thread_id=11, mode="dm", topic_key="c:stats", topic_mode="batch")


class Bot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat, text, **kwargs):
        self.sent.append((chat, text))
        return SimpleNamespace(message_id=23)


class LostCommit:
    """Commit real rows before throwing a synthetic acknowledgement loss."""
    def __init__(self, pool, *, hide_readback=False, precommit=False, rollback_commit=False, cancel_commit=False, cancel_readback=False):
        self.pool = pool
        self.hide_readback = hide_readback
        self.precommit = precommit
        self.rollback_commit = rollback_commit
        self.cancel_commit = cancel_commit
        self.cancel_readback = cancel_readback

    def __getattr__(self, name):
        return getattr(self.pool, name)

    async def execute(self, sql, *args):
        # Baseline uses autocommit rather than the explicit transaction.
        result = await self.pool.execute(sql, *args)
        if sql.startswith("INSERT INTO notification_topic_held"):
            raise TimeoutError("synthetic lost insert acknowledgement")
        return result

    async def fetchval(self, sql, *args):
        if self.cancel_readback and "FROM notification_topic_held" in sql:
            raise asyncio.CancelledError()
        if self.hide_readback and "FROM notification_topic_held" in sql:
            raise TimeoutError("synthetic readback unavailable")
        return await self.pool.fetchval(sql, *args)

    @asynccontextmanager
    async def acquire(self):
        async with self.pool.acquire() as conn:
            parent = self

            class Conn:
                def __getattr__(self, name):
                    return getattr(conn, name)

                def transaction(self, **kwargs):
                    tx = conn.transaction(**kwargs)
                    class Tx:
                        async def start(self):
                            await tx.start()

                        async def commit(self):
                            if parent.rollback_commit:
                                await tx.rollback()
                            else:
                                await tx.commit()
                            if parent.cancel_commit:
                                raise asyncio.CancelledError()
                            raise TimeoutError("synthetic lost commit acknowledgement")

                        async def rollback(self):
                            await tx.rollback()
                    return Tx()

                async def fetchval(self, sql, *args):
                    if parent.precommit and sql.startswith("INSERT INTO notification_topic_held"):
                        raise TimeoutError("synthetic precommit failure")
                    return await conn.fetchval(sql, *args)

            yield Conn()


async def clean(pool):
    await pool.execute("DELETE FROM notification_topic_held WHERE owner_id=$1", OWNER)
    await pool.execute("DELETE FROM notification_topic_counts WHERE owner_id=$1", OWNER)
    await pool.execute("DELETE FROM notification_outbox WHERE user_id=$1", OWNER)


async def count(pool):
    return await pool.fetchval("SELECT count(*) FROM notification_topic_held WHERE owner_id=$1", OWNER)


@pytest.mark.asyncio
async def test_lost_insert_ack_does_not_send_immediate_duplicate():
    async with asyncpg.create_pool(os.environ["INFRAGRAM_TEST_DSN"], min_size=1) as pool:
        await clean(pool)
        try:
            bot = Bot()
            result = await T.send(LostCommit(pool), bot, OWNER, "reports", "synthetic one", target=TARGET)
            assert result is T.HELD
            assert await count(pool) == 1
            assert bot.sent == []
        finally:
            await clean(pool)


@pytest.mark.asyncio
async def test_outbox_to_digest_transfer_is_one_atomic_ownership_move(monkeypatch):
    async with asyncpg.create_pool(os.environ["INFRAGRAM_TEST_DSN"], min_size=1) as pool:
        await clean(pool)
        try:
            async def target(*args, **kwargs):
                return TARGET
            monkeypatch.setattr(T, "target_for", target)
            assert await O.enqueue(pool, OWNER, "reports", "synthetic transfer")
            await pool.execute("UPDATE notification_outbox SET next_attempt_at=now() WHERE user_id=$1", OWNER)
            bot = Bot()
            await O.deliver_once(LostCommit(pool), bot)
            assert await count(pool) == 1
            assert await pool.fetchval("SELECT count(*) FROM notification_outbox WHERE user_id=$1", OWNER) == 0
            assert bot.sent == []
        finally:
            await clean(pool)


@pytest.mark.asyncio
async def test_outbox_lost_transfer_ack_and_readback_never_issues_a_second_send(monkeypatch):
    async with asyncpg.create_pool(os.environ["INFRAGRAM_TEST_DSN"], min_size=1) as pool:
        await clean(pool)
        try:
            async def target(*args, **kwargs):
                return TARGET
            monkeypatch.setattr(T, "target_for", target)
            assert await O.enqueue(pool, OWNER, "reports", "synthetic transfer unknown")
            await pool.execute("UPDATE notification_outbox SET next_attempt_at=now() WHERE user_id=$1", OWNER)
            bot = Bot()
            assert await O.deliver_once(LostCommit(pool, hide_readback=True), bot) == 0
            assert await count(pool) == 1
            assert await pool.fetchval("SELECT count(*) FROM notification_outbox WHERE user_id=$1", OWNER) == 0
            assert await O.deliver_once(pool, bot) == 0
            assert bot.sent == []
        finally:
            await clean(pool)


@pytest.mark.asyncio
async def test_independent_identical_notices_remain_two_entries():
    async with asyncpg.create_pool(os.environ["INFRAGRAM_TEST_DSN"], min_size=1) as pool:
        await clean(pool)
        try:
            bot = Bot()
            for _ in range(2):
                assert await T.send(pool, bot, OWNER, "reports", "same synthetic body", target=TARGET) is T.HELD
            assert await count(pool) == 2 and bot.sent == []
        finally:
            await clean(pool)


@pytest.mark.asyncio
async def test_unconfirmed_direct_admission_never_falls_back():
    async with asyncpg.create_pool(os.environ["INFRAGRAM_TEST_DSN"], min_size=1) as pool:
        await clean(pool)
        try:
            bot = Bot()
            with pytest.raises(T.DigestAdmissionUnknown):
                await T.send(LostCommit(pool, hide_readback=True), bot, OWNER, "reports",
                             "synthetic lost readback", target=TARGET)
            assert await count(pool) == 1 and bot.sent == []
        finally:
            await clean(pool)


@pytest.mark.asyncio
async def test_definite_precommit_failure_retains_existing_quiet_fallback():
    async with asyncpg.create_pool(os.environ["INFRAGRAM_TEST_DSN"], min_size=1) as pool:
        await clean(pool)
        try:
            bot = Bot()
            result = await T.send(LostCommit(pool, precommit=True), bot, OWNER, "reports",
                                  "synthetic definite no commit", target=TARGET)
            assert result.message_id == 23
            assert await count(pool) == 0
            assert bot.sent == [(OWNER, "synthetic definite no commit")]
        finally:
            await clean(pool)


@pytest.mark.asyncio
async def test_unknown_direct_aborted_commit_retains_only_fixed_diagnostic_marker():
    async with asyncpg.create_pool(os.environ["INFRAGRAM_TEST_DSN"], min_size=1) as pool:
        await clean(pool)
        try:
            bot = Bot()
            with pytest.raises(T.DigestAdmissionUnknown):
                await T.send(LostCommit(pool, rollback_commit=True), bot, OWNER, "reports",
                             "sensitive synthetic fixture not copied", target=TARGET)
            rows = await pool.fetch("SELECT text,delivery_state FROM notification_topic_held WHERE owner_id=$1", OWNER)
            assert [(r["text"], r["delivery_state"]) for r in rows] == [
                ("Приём в сводку не подтверждён", "unknown")]
            assert await T.held_unconfirmed_count(pool, OWNER) == 1
            assert await T.flush_due(pool, bot, every_s=0) == 0 and bot.sent == []
        finally:
            await clean(pool)


@pytest.mark.asyncio
async def test_aborted_outbox_transfer_can_retry_original_not_an_immediate_copy(monkeypatch):
    async with asyncpg.create_pool(os.environ["INFRAGRAM_TEST_DSN"], min_size=1) as pool:
        await clean(pool)
        try:
            async def target(*args, **kwargs):
                return TARGET
            monkeypatch.setattr(T, "target_for", target)
            assert await O.enqueue(pool, OWNER, "reports", "synthetic safe retry")
            await pool.execute("UPDATE notification_outbox SET next_attempt_at=now() WHERE user_id=$1", OWNER)
            bot = Bot()
            assert await O.deliver_once(LostCommit(pool, rollback_commit=True), bot) == 0
            assert await count(pool) == 0
            assert await pool.fetchval("SELECT count(*) FROM notification_outbox WHERE user_id=$1", OWNER) == 1
            assert bot.sent == []
            await pool.execute("UPDATE notification_outbox SET next_attempt_at=now() WHERE user_id=$1", OWNER)
            assert await O.deliver_once(pool, bot) == 0  # Held, not sent to Telegram.
            assert await count(pool) == 1
            assert await pool.fetchval("SELECT count(*) FROM notification_outbox WHERE user_id=$1", OWNER) == 0
            assert bot.sent == []
        finally:
            await clean(pool)


@pytest.mark.asyncio
async def test_retired_outbox_claim_cannot_insert_or_fall_back():
    async with asyncpg.create_pool(os.environ["INFRAGRAM_TEST_DSN"], min_size=1) as pool:
        await clean(pool)
        try:
            assert await O.enqueue(pool, OWNER, "reports", "synthetic retired claim")
            rid = await pool.fetchval("SELECT id FROM notification_outbox WHERE user_id=$1", OWNER)
            await pool.execute("UPDATE notification_outbox SET attempts=2 WHERE id=$1", rid)
            bot = Bot()
            with pytest.raises(T.DigestClaimRetired):
                await T.send(pool, bot, OWNER, "reports", "synthetic old attempt",
                             target=TARGET, outbox_claim=(rid, 1))
            assert await count(pool) == 0 and bot.sent == []
            assert await pool.fetchval("SELECT attempts FROM notification_outbox WHERE id=$1", rid) == 2
        finally:
            await clean(pool)


@pytest.mark.asyncio
@pytest.mark.parametrize("rolled_back", [False, True])
async def test_cancellation_after_commit_request_never_falls_back_and_propagates(rolled_back):
    async with asyncpg.create_pool(os.environ["INFRAGRAM_TEST_DSN"], min_size=1) as pool:
        await clean(pool)
        try:
            bot = Bot()
            with pytest.raises(asyncio.CancelledError):
                await T.send(LostCommit(pool, rollback_commit=rolled_back, cancel_commit=True),
                             bot, OWNER, "reports", "synthetic cancelled receipt", target=TARGET)
            rows = await pool.fetch("SELECT text,delivery_state FROM notification_topic_held WHERE owner_id=$1", OWNER)
            expected = ("Приём в сводку не подтверждён", "unknown") if rolled_back else (
                "synthetic cancelled receipt", "pending")
            assert [(r["text"], r["delivery_state"]) for r in rows] == [expected]
            assert bot.sent == []
        finally:
            await clean(pool)


@pytest.mark.asyncio
async def test_cancellation_during_commit_error_readback_is_reported_and_preserved(monkeypatch):
    from services import metrics
    observed = []
    monkeypatch.setattr(metrics, "inc", lambda name, *args: observed.append(name))
    async with asyncpg.create_pool(os.environ["INFRAGRAM_TEST_DSN"], min_size=1) as pool:
        await clean(pool)
        try:
            bot = Bot()
            with pytest.raises(asyncio.CancelledError):
                await T.send(LostCommit(pool, cancel_readback=True), bot, OWNER, "reports",
                             "synthetic readback cancellation", target=TARGET)
            assert await count(pool) == 1 and not bot.sent
            assert observed == ["infragram_notifications_digest_admission_unknown_total"]
        finally:
            await clean(pool)
