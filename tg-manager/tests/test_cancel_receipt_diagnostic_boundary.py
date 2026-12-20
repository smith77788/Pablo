"""A write error is not a receipt, and a later audit error cannot undo one."""
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services import operation_bus


@pytest.mark.asyncio
@pytest.mark.parametrize("path,diagnostic", [
    ("journal", "cancel_receipt_read_failed"),
    ("write", "cancel_receipt_write_unconfirmed"),
    ("announce", "cancel_receipt_publish_failed"),
    ("lost_race", None),
    ("ok", None),
])
async def test_cancel_receipt_classifies_the_confirmed_boundary(monkeypatch, caplog, path, diagnostic):
    import sys
    from services import op_status

    private = "private-fixture://untrusted-driver-text"
    failure = RuntimeError(private)
    read = AsyncMock(return_value=(2, 1))
    write = AsyncMock(return_value="UPDATE 0" if path == "lost_race" else "UPDATE 1")
    announce = AsyncMock()
    locations = {"journal": read, "write": write, "announce": announce}
    if path in locations:
        locations[path].side_effect = failure
    worker = SimpleNamespace(_journal_counters=read, _announce_op_outcome=announce)
    monkeypatch.setitem(sys.modules, "services.op_worker", worker)
    import services
    monkeypatch.setattr(services, "op_worker", worker, raising=False)
    finish = datetime(2026, 12, 19, tzinfo=timezone.utc)

    await operation_bus._close_cancelled_pending(
        SimpleNamespace(execute=write), 12, 34, "fixture", {}, finished_at=finish,
    )

    read.assert_awaited_once()
    if path == "journal":
        write.assert_not_awaited()
    else:
        assert write.await_count == 1
        assert write.await_args.args[3:] == (34, finish)
    if path in ("announce", "ok"):
        announce.assert_awaited_once()
        assert announce.await_args.args[1:8] == (12, 34, "fixture", {}, op_status.CANCELLED, 2, 1)
    else:
        announce.assert_not_awaited()
    records = [r.getMessage() for r in caplog.records if r.name == operation_bus.__name__]
    if diagnostic:
        assert len(records) == 1
        assert diagnostic in records[0]
        assert "RuntimeError" in records[0]
    else:
        assert not records
    assert private not in caplog.text
