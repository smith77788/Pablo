"""T10: подтверждённый health-claim поднимает задачу `op:{id}`.

`_process_pending` с `health_hint_ids` обязан создать asyncio-задачу с именем
`op:<id>` — по нему `_fence_lost_ops` и `_enforce_owner_stops` находят работу.
Unconfirmed commit намеренно НЕ стартует handler (билет на reconcile).
"""
from __future__ import annotations

import asyncio

import pytest


@pytest.mark.asyncio
async def test_confirmed_health_claim_starts_named_task(monkeypatch):
    from services import op_worker as w

    monkeypatch.setattr(w, "_shutting_down", False)
    monkeypatch.setattr(w, "_MAX_PARALLEL", 4)
    monkeypatch.setattr(w, "_MAX_PARALLEL_PER_OWNER", 4)
    monkeypatch.setattr(w, "_active_op_ids", set())
    monkeypatch.setattr(w, "_active_op_tasks", set())
    monkeypatch.setattr(w, "_op_started_mono", {})

    row = {
        "id": 4242,
        "owner_id": 7,
        "op_type": "check_accounts_health",
        "params": {},
        "dispatch_claimed_at": "2026-01-01T00:00:00Z",
    }

    class _Conn:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        class _Tx:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

        def transaction(self):
            return self._Tx()

        async def execute(self, *a, **k):
            return "OK"

        async def fetch(self, sql, *args, **kwargs):
            return [dict(row)]

        async def fetchrow(self, *a, **k):
            return None

    class _Acquire:
        def __init__(self, conn):
            self.conn = conn

        async def __aenter__(self):
            return self.conn

        async def __aexit__(self, *a):
            return False

    class _Pool:
        def acquire(self, *a, **k):
            return _Acquire(_Conn())

        async def fetch(self, sql, *args, **kwargs):
            return [dict(row)]

        async def fetchrow(self, sql, *args, **kwargs):
            return None

        async def execute(self, sql, *args, **kwargs):
            return "OK"

    names: list[str] = []
    real_create = asyncio.create_task

    def spy_create(coro, *, name=None, **kw):
        names.append(name or "")
        return real_create(coro, name=name, **kw)

    monkeypatch.setattr(asyncio, "create_task", spy_create)

    async def fake_run(*a, **k):
        return {"status": "done"}

    monkeypatch.setattr(w, "_run_op_task_guarded", fake_run)
    monkeypatch.setattr(w, "_safe_execute", lambda *a, **k: asyncio.sleep(0, result=None))
    monkeypatch.setattr(w, "_apply_pause_requested" if False else "_shutting_down", False)

    await w._process_pending(_Pool(), None, health_hint_ids=(4242,))
    await asyncio.sleep(0)

    assert "op:4242" in names, (
        f"health-claim не поднял задачу op:4242; create_task names={names}")
