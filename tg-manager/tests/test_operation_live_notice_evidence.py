"""A live operation notice is not evidence of an ETA or a saved outcome."""
from types import SimpleNamespace

import pytest


@pytest.mark.asyncio
async def test_notice_uses_only_queue_evidence_and_keeps_one_live_message(monkeypatch):
    import asyncio
    from services import op_worker as worker

    # First read has counters carried over from a previous attempt; subsequent
    # samples include malformed old data and a full queue counter before finish.
    samples = iter([
        (90, 100, "running"), (90, 100, "running"), (90, 100, "running"),
        (101, 100, "running"), (101, 100, "running"),
        (100, 100, "running"), (100, 100, "running"), (100, 100, "done"),
    ])
    elapsed = 900
    notices, ended = [], []

    async def tick(seconds):
        nonlocal elapsed
        assert seconds == 15
        elapsed += seconds

    async def fetch(*args, **kwargs):
        done, total, status = next(samples)
        return {"done_items": done, "total_items": total, "status": status}

    async def send(*args, **kwargs):
        notices.append((args[2], args[4], kwargs))

    async def clear(*args):
        ended.append(args)

    monkeypatch.setattr(worker, "asyncio", SimpleNamespace(sleep=tick, CancelledError=asyncio.CancelledError))
    monkeypatch.setattr(worker, "time", SimpleNamespace(time=lambda: elapsed))
    monkeypatch.setattr(worker, "_safe_fetchrow", fetch)
    monkeypatch.setattr(worker.db, "notify_if_enabled", send)
    monkeypatch.setattr(worker.db, "notify_live_done", clear)
    await worker._progress_monitor("pool", None, 712, 111, "deploy_network")

    assert len(notices) == 3, notices
    assert "По счётчику: 90 из 100" in notices[0][1]
    assert "Время завершения неизвестно" in notices[0][1]
    assert "Счётчики расходятся" in notices[1][1] and "101" not in notices[1][1]
    assert "По счётчику: 100 из 100" in notices[2][1]
    assert "Итог ещё не подтверждён" in notices[2][1]
    for owner, body, options in notices:
        assert owner == 111
        assert all(x not in body for x in ("ETA", "/мин", "100%"))
        assert options["live_key"] == "op-progress:712"
        assert options["dedup_key"] == "progress:712"
        assert options["link"]
    assert ended == [("pool", 111, "op-progress:712")]
