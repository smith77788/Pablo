"""Exercise fire-and-forget completion without retrieving the result in the caller."""

import asyncio
import logging

from services import bg_tasks


def test_unawaited_background_failure_logs_only_its_class(caplog):
    async def fail():
        raise OSError("private-payload-canary")

    async def go():
        task = bg_tasks.spawn(fail(), name="private-task-name-canary")
        await asyncio.wait({task})
        assert task.done() and task not in bg_tasks._bg_tasks
        return task  # Keep a strong reference; do not rely on GC to report.

    task = asyncio.run(go())
    records = [r for r in caplog.records if r.name == bg_tasks.__name__]
    assert len(records) == 1
    assert records[0].levelno == logging.ERROR
    assert "OSError" in records[0].getMessage()
    assert records[0].exc_info is None
    assert "private-" not in caplog.text
    assert isinstance(task.exception(), OSError)


def test_success_and_cancellation_do_not_log_background_errors(caplog):
    async def complete():
        return "stored"

    async def wait():
        await asyncio.Event().wait()

    async def go():
        success = bg_tasks.spawn(complete())
        cancelled = bg_tasks.spawn(wait())
        cancelled.cancel()
        await asyncio.wait({success, cancelled})
        assert success.result() == "stored" and cancelled.cancelled()
        assert not {success, cancelled} & bg_tasks._bg_tasks

    asyncio.run(go())
    assert not [r for r in caplog.records if r.name == bg_tasks.__name__]


def test_drain_does_not_log_pending_task_names(caplog):
    async def wait():
        await asyncio.Event().wait()

    async def go():
        task = bg_tasks.spawn(wait(), name="private-drain-name-canary")
        report = await bg_tasks.drain(0)
        await asyncio.sleep(0)
        assert report == {"done": 0, "cancelled": 1}
        assert task.cancelled()

    asyncio.run(go())
    assert "private-drain-name-canary" not in caplog.text
    assert "сохранение не подтверждено" in caplog.text


def test_drain_wait_error_logs_class_without_payload(caplog, monkeypatch):
    async def wait():
        await asyncio.Event().wait()

    async def go():
        async def fail_wait(*_args, **_kwargs):
            raise OSError("private-drain-error-canary")

        task = bg_tasks.spawn(wait())
        with monkeypatch.context() as m:
            m.setattr(bg_tasks.asyncio, "wait", fail_wait)
            report = await bg_tasks.drain(0.1)
        await asyncio.sleep(0)
        assert report == {"done": 0, "cancelled": 1}
        assert task.cancelled()

    asyncio.run(go())
    assert "OSError" in caplog.text
    assert "private-drain-error-canary" not in caplog.text
