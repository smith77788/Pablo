"""Synthetic worker failures exercise actual exception branches; no Telegram/DB."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest

from services import op_worker
from services import infra_memory

_DSN_PASSWORD = "synthetic-not-a-real-password" * 14
# All old preview lengths fall inside this password, before the @ delimiter.
_MESSAGE = f"read <detail> failed: postgres://synthetic:{_DSN_PASSWORD}@local.invalid"


@pytest.mark.parametrize("phase", ["prologue", "execution"])
@pytest.mark.parametrize("requeued", [False, True])
def test_exception_is_masked_before_persistence_and_display(monkeypatch, phase, requeued):
    raw = RuntimeError(_MESSAGE)
    closed = AsyncMock(return_value=True)
    announce = AsyncMock()
    audit = AsyncMock()
    notify = AsyncMock()
    retry = AsyncMock(return_value=requeued)
    recurring = AsyncMock()

    for name, replacement in {
        "_maybe_requeue": retry,
        "_op_closed_by_us": closed,
        "_journal_counters": AsyncMock(return_value=(2, 1)),
        "_announce_op_outcome": announce,
        "_audit": audit,
        "_circuit_breaker_record": AsyncMock(),
        "_notify_owner_about_op": notify,
        "_notify_operation_failed_attempt": notify,
        "_reschedule_recurring": recurring,
        "_safe_fetchrow": AsyncMock(return_value=None),
        "_safe_fetch": AsyncMock(return_value=[]),
        "_notify_operation_accepted": AsyncMock(),
        "_deactivate_dead_session": AsyncMock(),
        "_failed_after_the_op_was_closed": AsyncMock(return_value=False),
        "release_operation_accounts": AsyncMock(),
        "_admit_claimed_dispatch": AsyncMock(return_value=True),
    }.items():
        monkeypatch.setattr(op_worker, name, replacement)
    monkeypatch.setattr(infra_memory, "record_account_op", lambda *args, **kwargs: None)
    monkeypatch.setattr(op_worker, "_QUIET_PROGRESS_OPS", {"synthetic"})

    async def boom(*args, **kwargs):
        raise raw

    async def run_handler(pool, coro, *args):
        return await coro

    async def new_semaphore(owner):
        return asyncio.Semaphore(1)

    if phase == "prologue":
        monkeypatch.setattr(op_worker, "_run_op_task", boom)
    else:
        monkeypatch.setattr(op_worker, "handler_for", lambda op_type: boom)
        monkeypatch.setattr(op_worker, "_run_with_stall_guard", run_handler)
        monkeypatch.setattr(op_worker, "circuit_breaker_status", AsyncMock(return_value={}))
        monkeypatch.setattr(op_worker, "_get_owner_semaphore", new_semaphore)
        monkeypatch.setattr(op_worker.db, "get_proxy_policy", AsyncMock(return_value="strict"))

    row = {"id": 421, "owner_id": 555, "op_type": "synthetic", "params": {},
           "dispatch_claimed_at": datetime(2026, 12, 6, tzinfo=timezone.utc)}
    asyncio.run(op_worker._run_op_task_guarded(None, object(), row))
    assert retry.await_args.args[2] is raw  # retry classifier still sees original exception
    if requeued:
        closed.assert_not_awaited()
        notify.assert_not_awaited()
        return

    args = closed.await_args.args
    assert args[5] == "partial"
    result = json.loads(args[6])
    assert (result["ok"], result["failed"]) == (2, 1)
    diagnostic = repr((args[2:], announce.await_args, notify.await_args,
                       audit.await_args, recurring.await_args))
    assert "synthetic-not-a-real-password" not in diagnostic
    assert "postgres://synthetic:***@local.invalid" in diagnostic
    if phase == "prologue":
        assert "&lt;detail&gt;" in notify.await_args.args[3]


def test_preview_masks_session_and_bot_token_before_cutting():
    token_secret = "NotAToken_Z9" * 5
    session = "1" + "FakeSession_Ab9" * 10
    preview = op_worker._operation_exception_preview(
        RuntimeError(f"synthetic: 12345678:{token_secret} {session}"))
    assert preview == "synthetic: 12345678:*** ***"


def test_preview_omits_a_message_too_long_to_scan():
    prefix = "read failed: postgres://synthetic:"
    enormous = prefix + ("arbitrary" * 1000) + "@local.invalid"
    assert op_worker._operation_exception_preview(RuntimeError(enormous)) == "Подробности ошибки скрыты"


def test_preview_handles_failed_stringification_or_masking(monkeypatch):
    class BadString(RuntimeError):
        def __str__(self):
            raise ValueError("no preview")

    def broken_mask(*args, **kwargs):
        raise RuntimeError("no preview")

    assert op_worker._operation_exception_preview(BadString()) == "Подробности ошибки скрыты"
    monkeypatch.setattr(op_worker, "redact_secrets", broken_mask)
    assert op_worker._operation_exception_preview(RuntimeError(_MESSAGE)) == "Подробности ошибки скрыты"


def test_preview_preserves_ordinary_diagnostic_and_bounds_storage():
    ordinary = "Аккаунт не подключён"
    assert op_worker._operation_exception_preview(RuntimeError(ordinary)) == ordinary
    assert op_worker._operation_exception_preview(RuntimeError("x" * 600)) == "x" * 500
