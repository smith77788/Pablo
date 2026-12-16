"""Очередь доставки уведомлений на живой базе.

Заглушка пула SQL не исполняет, а у очереди всё держится на самом запросе:
потолок на получателя в INSERT, захват строк под FOR UPDATE SKIP LOCKED со
сдвигом срока (два процесса одну строку не берут), удаление доставленного.
"""
from __future__ import annotations

import asyncio
import os

import pytest

from services import notify_outbox

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
UID = 994377

_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


@pytest.fixture(scope="module")
def pool():
    if not DSN:
        pytest.skip("нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")
    import asyncpg

    async def _mk():
        return await asyncpg.create_pool(DSN, min_size=1, max_size=4)

    try:
        p = _run(_mk())
    except Exception as exc:
        pytest.skip(f"Postgres по INFRAGRAM_TEST_DSN недоступен: {str(exc)[:120]}")
    yield p
    _run(p.execute("DELETE FROM notification_outbox WHERE user_id = ANY($1::bigint[])", [UID, UID + 1]))
    _run(p.close())


@pytest.fixture(autouse=True)
def _clean(pool):
    # Вся таблица, не только свои uid: deliver_once ходит по ВСЕМ созревшим
    # строкам, и хвосты соседних тестов делали «свежая строка не созрела» ложью.
    _run(pool.execute("DELETE FROM notification_outbox"))
    yield


class _Bot:
    def __init__(self, fail=False):
        self.fail = fail
        self.sent: list[str] = []

    async def send_message(self, uid, text, **kw):
        if self.fail:
            raise RuntimeError("Bad Gateway")
        self.sent.append(text)


def test_enqueue_then_deliver_when_due(pool):
    assert _run(notify_outbox.enqueue(pool, UID, "op_complete", "<b>итог</b>",
                                      error="Bad Gateway"))
    # Свежая строка не созрела (первая пауза ~30 с) — проход её не трогает.
    bot = _Bot()
    assert _run(notify_outbox.deliver_once(pool, bot)) == 0
    _run(pool.execute("UPDATE notification_outbox SET next_attempt_at = now() WHERE user_id=$1", UID))
    assert _run(notify_outbox.deliver_once(pool, bot)) == 1
    assert "итог" in bot.sent[0]
    assert _run(pool.fetchval(
        "SELECT COUNT(*) FROM notification_outbox WHERE user_id=$1", UID)) == 0


def test_a_failed_attempt_is_rescheduled_not_lost(pool):
    _run(notify_outbox.enqueue(pool, UID, "op_complete", "x"))
    _run(pool.execute("UPDATE notification_outbox SET next_attempt_at = now() WHERE user_id=$1", UID))
    _run(notify_outbox.deliver_once(pool, _Bot(fail=True)))
    row = _run(pool.fetchrow(
        "SELECT attempts, next_attempt_at > now() AS later, last_error "
        "FROM notification_outbox WHERE user_id=$1", UID))
    assert row["attempts"] == 1 and row["later"] and "Bad Gateway" in row["last_error"]


def test_two_processes_do_not_take_the_same_row(pool):
    _run(notify_outbox.enqueue(pool, UID, "op_complete", "x"))
    _run(pool.execute("UPDATE notification_outbox SET next_attempt_at = now() WHERE user_id=$1", UID))

    async def _both():
        return await asyncio.gather(notify_outbox._claim(pool),
                                    notify_outbox._claim(pool))

    a, b = _run(_both())
    assert len(a) + len(b) == 1


def test_per_recipient_cap(pool, monkeypatch):
    monkeypatch.setattr(notify_outbox, "_PER_USER_CAP", 2)
    assert _run(notify_outbox.enqueue(pool, UID, "p", "1"))
    assert _run(notify_outbox.enqueue(pool, UID, "p", "2"))
    assert not _run(notify_outbox.enqueue(pool, UID, "p", "3"))


def test_concurrent_enqueue_enforces_the_cap_without_blocking_another_owner(pool, monkeypatch):
    monkeypatch.setattr(notify_outbox, "_PER_USER_CAP", 2)
    other = UID + 1

    async def exercise():
        # A brief insert delay puts the old COUNT snapshots on the same row
        # count. There is no Telegram and both recipients are synthetic.
        await pool.execute("""
            CREATE OR REPLACE FUNCTION test_outbox_slow_insert() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.user_id = 994377 THEN PERFORM pg_sleep(0.05); END IF;
                RETURN NEW;
            END; $$;
            CREATE TRIGGER test_outbox_slow_insert BEFORE INSERT ON notification_outbox
            FOR EACH ROW EXECUTE FUNCTION test_outbox_slow_insert();
        """)
        try:
            assert await notify_outbox.enqueue(pool, UID, "p", "existing")
            accepted = await asyncio.gather(*(
                notify_outbox.enqueue(pool, UID, "p", str(i)) for i in range(24)
            ))
            assert sum(accepted) == 1, accepted
            assert await pool.fetchval(
                "SELECT COUNT(*) FROM notification_outbox WHERE user_id=$1", UID,
            ) == 2
        finally:
            await pool.execute("""
                DROP TRIGGER test_outbox_slow_insert ON notification_outbox;
                DROP FUNCTION test_outbox_slow_insert();
            """)
        async with pool.acquire() as conn, conn.transaction():
            # The acceptance lock is scoped to the recipient, not the table.
            await conn.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
                f"notification-outbox:{UID}",
            )
            assert await asyncio.wait_for(
                notify_outbox.enqueue(pool, other, "p", "isolated"), 2,
            )

    _run(exercise())


def test_slow_delivery_times_out_and_other_owner_gets_report(pool, monkeypatch):
    monkeypatch.setattr(notify_outbox, "_SEND_TIMEOUT_S", 0.05, raising=False)
    other = UID + 1

    class Bot:
        def __init__(self):
            self.sent = []
            self.cancelled = False

        async def send_message(self, uid, text, **kw):
            if uid == UID:
                try:
                    await asyncio.Future()
                finally:
                    self.cancelled = True
            self.sent.append((uid, text))

    async def exercise():
        assert await notify_outbox.enqueue(pool, UID, "p", "slow")
        assert await notify_outbox.enqueue(pool, other, "p", "fast")
        await pool.execute(
            "UPDATE notification_outbox SET next_attempt_at=now() WHERE user_id = ANY($1::bigint[])",
            [UID, other],
        )
        bot = Bot()
        assert await asyncio.wait_for(notify_outbox.deliver_once(pool, bot), 1) == 1
        assert bot.cancelled and len(bot.sent) == 1 and bot.sent[0][0] == other
        pending = await pool.fetchrow("""
            SELECT attempts, next_attempt_at>now() AS scheduled
              FROM notification_outbox WHERE user_id=$1
        """, UID)
        assert pending["attempts"] == 1 and pending["scheduled"]
        await pool.execute(
            "UPDATE notification_outbox SET next_attempt_at=now() WHERE user_id=$1", UID,
        )
        recovered = _Bot()
        assert await notify_outbox.deliver_once(pool, recovered) == 1
        assert len(recovered.sent) == 1 and "slow" in recovered.sent[0]

    _run(exercise())


@pytest.mark.parametrize("failure", [False, True])
def test_old_worker_cannot_delete_or_reschedule_a_new_claim(pool, monkeypatch, failure):
    monkeypatch.setattr(notify_outbox, "_SEND_TIMEOUT_S", 5, raising=False)

    async def exercise():
        started, release = asyncio.Event(), asyncio.Event()

        class Bot:
            async def send_message(self, *a, **kw):
                started.set()
                await release.wait()
                if failure:
                    raise RuntimeError("old failure")

        assert await notify_outbox.enqueue(pool, UID, "p", "report")
        rid = await pool.fetchval("SELECT id FROM notification_outbox WHERE user_id=$1", UID)
        await pool.execute("UPDATE notification_outbox SET next_attempt_at=now() WHERE id=$1", rid)
        worker = asyncio.create_task(notify_outbox.deliver_once(pool, Bot()))
        try:
            await asyncio.wait_for(started.wait(), 2)
            # Move this one fixture row's lease into the past, as on restart.
            await pool.execute("UPDATE notification_outbox SET next_attempt_at=now() WHERE id=$1", rid)
            claimed, = await notify_outbox._claim(pool)
            assert claimed["attempts"] == 2
            before = await pool.fetchrow(
                "SELECT attempts, next_attempt_at, last_error FROM notification_outbox WHERE id=$1", rid,
            )
        finally:
            release.set()
            await worker
        assert await pool.fetchrow(
            "SELECT attempts, next_attempt_at, last_error FROM notification_outbox WHERE id=$1", rid,
        ) == before

    _run(exercise())


def test_retry_after_protects_already_queued_messages_in_later_batches(pool, monkeypatch):
    """One Telegram rejection must not let the next batch retry that chat early."""
    monkeypatch.setattr(notify_outbox, "_BATCH", 1)
    other = UID + 1

    class Limit(Exception):
        retry_after = 600

    class Bot:
        def __init__(self):
            self.sent = []

        async def send_message(self, uid, text, **kwargs):
            self.sent.append(uid)
            if uid == UID:
                raise Limit("Too Many Requests")

    async def exercise():
        for uid, text in ((UID, "first"), (UID, "second"),
                          (UID, "later"), (other, "independent")):
            assert await notify_outbox.enqueue(pool, uid, "p", text)
        await pool.execute(
            "UPDATE notification_outbox SET next_attempt_at=now() WHERE user_id=ANY($1::bigint[])",
            [UID, other],
        )
        later = await pool.fetchval(
            "UPDATE notification_outbox SET next_attempt_at=now()+interval '1 day' "
            "WHERE user_id=$1 AND text='later' RETURNING next_attempt_at", UID,
        )
        bot = Bot()
        assert await notify_outbox.deliver_once(pool, bot) == 0
        assert await notify_outbox.deliver_once(pool, bot) == 1
        assert bot.sent == [UID, other], "a Telegram wait was shortened across batch boundaries"
        first, second, future = await pool.fetch(
            """SELECT attempts, next_attempt_at, extract(epoch FROM next_attempt_at-now()) AS wait
                 FROM notification_outbox WHERE user_id=$1 ORDER BY id""", UID,
        )
        assert first["attempts"] == 1 and second["attempts"] == 0
        assert first["wait"] >= 600 and second["wait"] >= 600
        assert future["next_attempt_at"] == later

    _run(exercise())


def test_acknowledged_delivery_survives_a_single_delete_failure(pool):
    """Retry the fenced acknowledgement, never the acknowledged send."""
    class BlipPool:
        def __init__(self):
            self.deletes = 0

        async def execute(self, query, *args):
            if query.startswith("DELETE FROM notification_outbox"):
                self.deletes += 1
                if self.deletes == 1:
                    raise ConnectionError("lost connection before DELETE")
            return await pool.execute(query, *args)

        def __getattr__(self, key):
            return getattr(pool, key)

    async def exercise():
        assert await notify_outbox.enqueue(pool, UID, "p", "only once")
        await pool.execute("UPDATE notification_outbox SET next_attempt_at=now() WHERE user_id=$1", UID)
        flaky, bot = BlipPool(), _Bot()
        assert await notify_outbox.deliver_once(flaky, bot) == 1
        # Even if the remaining lease would expire, there must be no row left.
        await pool.execute("UPDATE notification_outbox SET next_attempt_at=now() WHERE user_id=$1", UID)
        assert await notify_outbox.deliver_once(flaky, bot) == 0
        assert flaky.deletes == 2 and len(bot.sent) == 1

    _run(exercise())
