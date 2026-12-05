"""In-memory notification is limited to local, non-promotional Factory launches."""
import asyncio

from services import factory_dispatch_hint as hints
from services.factory_roster import PRIVATE_ROSTER_VERSION_KEY


def test_safe_scope_and_bounded_mailbox(monkeypatch):
    monkeypatch.setattr(hints,"_current",None)

    async def run():
        pool = object()
        box = hints.listen(pool)
        for name in ("seed_count","engage_count","username_template","username_pattern","first_post","pin_first_post","unexpected"):
            hints.offer(pool,"bulk_create_channels",{name:1},11,1)
        hints.offer(object(),"bulk_create_channels",{},11,1)
        hints.offer(pool,"bot_factory",{},11,1)
        hints.offer(pool,"bulk_create_channels",{},11,51)
        assert not box.ready.is_set()
        for op in range(1,50):
            hints.offer(pool,"bulk_create_channels",{"first_post":"","is_group":True,PRIVATE_ROSTER_VERSION_KEY:True},op,50)
        assert set(await box.take(.2))==set(range(1,33))
        assert not box.ready.is_set()
        assert await box.take(.001)==[]

    asyncio.run(run())


def test_lease_waits_are_bounded_and_do_not_poll_idle_database(monkeypatch):
    from datetime import datetime, timezone
    from unittest.mock import AsyncMock

    monkeypatch.setattr(hints, '_current', None)

    async def run():
        pool = AsyncMock()
        gate = hints.FactoryWake(pool)
        now = datetime.now(timezone.utc)
        await gate.advance_ready_waits()
        for op in range(1,99):
            gate.watch(op,12,now,{10,20})
        assert len(gate.waits)==32
        pool.fetch.assert_not_awaited()
        pool.fetch.return_value = []
        await gate.advance_ready_waits()
        assert len(gate.waits)==32
        pool.fetch.return_value = [{"id": i} for i in range(1,33)]
        await gate.advance_ready_waits()
        await gate.advance_ready_waits()
        assert pool.fetch.await_count == 2
        assert pool.fetch.await_args.args[1] == list(range(1,33))
        assert pool.fetch.await_args.kwargs["timeout"] == 1.0
        assert not gate.waits

        polling_only = hints.listen(pool, immediate=False)
        hints.offer(pool,"bulk_create_channels",{},17,6)
        assert await polling_only.take(.001) == []

    asyncio.run(run())
