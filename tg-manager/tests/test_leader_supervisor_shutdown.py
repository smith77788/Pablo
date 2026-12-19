"""The leader wrapper owns shutdown until the service finishes cleanup."""
import asyncio

import pytest

from services import service_supervisor as ss


@pytest.mark.parametrize(("leader_lost_first", "diagnostics_fail"), [
    (False, False), (True, False), (True, True),
])
def test_cancellation_joins_cleanup_without_restart(monkeypatch, leader_lost_first, diagnostics_fail):
    if diagnostics_fail:
        def diagnostic(*_args, **_kwargs):
            raise ValueError("synthetic supervisor logger failure")

        monkeypatch.setattr(ss.log, "warning", diagnostic)

    async def scenario():
        leader = True
        entered = asyncio.Event()
        cleaning = asyncio.Event()
        finish = asyncio.Event()
        cleaned = asyncio.Event()
        starts = 0
        child = None

        async def service():
            nonlocal starts, child
            starts += 1
            child = asyncio.current_task()
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaning.set()
                await finish.wait()
                cleaned.set()

        wrapper = asyncio.create_task(ss.supervise_while_leader(
            "leader_shutdown_probe", service, is_leader=lambda: leader,
            poll_s=0.001))
        try:
            await asyncio.wait_for(entered.wait(), 1)
            if leader_lost_first:
                leader = False
                await asyncio.wait_for(cleaning.wait(), 1)
                leader = True
            wrapper.cancel()
            await asyncio.wait_for(cleaning.wait(), 1)
            await asyncio.sleep(0)
            assert not wrapper.done()
            assert child is not None and not child.done()
            # A second shutdown request must not interrupt child cleanup.
            wrapper.cancel()
            await asyncio.sleep(0)
            assert not wrapper.done()
            assert not child.done()
            finish.set()
            done, _ = await asyncio.wait({wrapper}, timeout=1)
            assert wrapper in done
            with pytest.raises(asyncio.CancelledError):
                wrapper.result()
            assert cleaned.is_set()
            assert starts == 1
        finally:
            finish.set()
            leader = False
            for _ in range(3):
                if wrapper.done():
                    break
                wrapper.cancel()
                await asyncio.wait({wrapper}, timeout=0.02)
            if wrapper.done() and not wrapper.cancelled():
                wrapper.exception()

    asyncio.run(scenario())


@pytest.mark.parametrize("budget_exhausted", [False, True])
def test_process_shutdown_reports_only_drained_leader_services(budget_exhausted):
    """Run the production drain helper with real tasks and a synthetic pool."""
    import ast
    import logging
    from pathlib import Path

    main = Path(__file__).resolve().parents[1] / "main.py"
    drain = next(
        node for node in ast.parse(main.read_text(encoding="utf-8")).body
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "_stop_background_loops"
    )

    async def scenario():
        entered, draining, allow_cleanup = asyncio.Event(), asyncio.Event(), asyncio.Event()
        saved = []
        pool_closed = False

        async def service():
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                draining.set()
                await allow_cleanup.wait()
                if not pool_closed:
                    saved.append("final write")

        wrapper = asyncio.create_task(ss.supervise_while_leader(
            "leader_process_drain_probe", service, is_leader=lambda: True, poll_s=0.01,
        ))
        env = {"asyncio": asyncio, "_BG_TASKS": {wrapper}, "log": logging.getLogger(__name__)}
        exec(compile(ast.Module(body=[drain], type_ignores=[]), str(main), "exec"), env)
        stop = None
        try:
            await asyncio.wait_for(entered.wait(), 1)
            stop = asyncio.create_task(env["_stop_background_loops"](0 if budget_exhausted else 0.5))
            await asyncio.wait_for(draining.wait(), 1)
            if budget_exhausted:
                assert await asyncio.wait_for(stop, 1) == 0
                assert not wrapper.done()
                assert not saved
            else:
                for _ in range(4):
                    await asyncio.sleep(0)
                assert not stop.done(), "process drain reported success before final write"
                allow_cleanup.set()
                assert await asyncio.wait_for(stop, 1) == 1
                assert saved == ["final write"]
            pool_closed = True
        finally:
            allow_cleanup.set()
            if not wrapper.done() and not wrapper.cancelling():
                wrapper.cancel()
            if stop is not None and not stop.done():
                stop.cancel()
            tasks = {wrapper} if stop is None else {wrapper, stop}
            done, _ = await asyncio.wait(tasks, timeout=1)
            for task in done:
                if not task.cancelled():
                    task.exception()

    asyncio.run(scenario())


@pytest.mark.parametrize("failure_after_cleanup", [False, True])
def test_supervisor_shutdown_never_restarts_pass_that_catches_cancel(failure_after_cleanup):
    async def scenario():
        entered = asyncio.Event()
        second_pass = asyncio.Event()
        alerts = []
        starts = 0

        async def alert(*args):
            alerts.append(args)

        async def service():
            nonlocal starts
            starts += 1
            if starts == 1:
                entered.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    if failure_after_cleanup:
                        raise RuntimeError("synthetic cleanup failure") from None
                    return
            second_pass.set()
            await asyncio.Event().wait()

        wrapper = asyncio.create_task(ss.supervise(
            "shutdown_swallow_probe", service, restart_delay=0,
            restart_on_return=True, alert=alert))
        try:
            await asyncio.wait_for(entered.wait(), 1)
            wrapper.cancel()
            done, _ = await asyncio.wait({wrapper}, timeout=0.15)
            assert wrapper in done, "shutdown remained pending after the service stopped"
            assert wrapper.cancelled()
            assert starts == 1
            assert not second_pass.is_set()
            assert alerts == []
        finally:
            if not wrapper.done():
                wrapper.cancel()
                await asyncio.wait({wrapper}, timeout=1)
            if wrapper.done() and not wrapper.cancelled():
                wrapper.exception()

    asyncio.run(scenario())
