"""Run the real main finally path without importing the bot or opening I/O."""
import ast
import asyncio
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


def main_cleanup(pool, http, session, calls, *, phase_actions=None, logger=None, body_error=None):
    source = Path(__file__).resolve().parents[1] / "main.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    main = next(node for node in tree.body if isinstance(node, ast.AsyncFunctionDef) and node.name == "main")
    outer = next(node for node in ast.walk(main) if isinstance(node, ast.Try)
                 and any(isinstance(part, ast.Try) and part.body
                         and ast.unparse(part.body[0]).startswith("await op_worker.shutdown(")
                         for part in node.finalbody))

    async def phase(name):
        calls.append(name)
        action = (phase_actions or {}).get(name)
        if action is not None:
            await action()

    async def worker(*_args, **_kwargs):
        await phase("worker")

    async def background(*_args, **_kwargs):
        await phase("background")

    async def drain(*_args, **_kwargs):
        await phase("drain")

    ns = dict(pool=pool, http=http, bot=SimpleNamespace(session=session), asyncio=asyncio,
              op_worker=SimpleNamespace(shutdown=worker), _stop_background_loops=background,
              bg_tasks=SimpleNamespace(drain=drain), log=logger or logging.getLogger(__name__),
              sys=sys, body_error=body_error)
    helper = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
              and node.name in {"_close_runtime_resources", "_shutdown_warning"}]
    probe = ast.parse("async def run(): pass").body[0]
    probe.body = (outer.finalbody if body_error is None else
                  [ast.Try(body=[ast.parse('raise body_error').body[0]], handlers=[],
                           orelse=[], finalbody=outer.finalbody)])
    mod = ast.fix_missing_locations(ast.Module(body=[*helper, probe], type_ignores=[]))
    exec(compile(mod, str(source), "exec"), ns)
    return ns["run"]()


@pytest.mark.parametrize(("failure_kinds", "observed"), [
    ({}, None),
    ({"pool": OSError}, "pool"),
    ({"http": RuntimeError}, "http"),
    ({"session": OSError}, "session"),
    ({"pool": OSError, "http": RuntimeError}, "pool"),
    ({"pool": asyncio.CancelledError}, "pool"),
    ({"pool": OSError, "session": asyncio.CancelledError}, "session"),
])
def test_main_attempts_every_resource_close_in_order(failure_kinds, observed):
    calls = []
    errors = {name: kind("synthetic-" + name) for name, kind in failure_kinds.items()}

    def resource(name):
        async def close():
            calls.append(name)
            if name in errors:
                raise errors[name]
        return SimpleNamespace(close=close)

    cleanup = main_cleanup(resource("pool"), resource("http"), resource("session"), calls)
    if observed:
        with pytest.raises(type(errors[observed])) as caught:
            asyncio.run(cleanup)
        assert caught.value is errors[observed]
    else:
        asyncio.run(cleanup)
    assert calls == ["worker", "background", "drain", "pool", "http", "session"]


def test_external_cancellation_of_pool_close_still_closes_http_and_session():
    async def scenario():
        calls = []
        in_pool = asyncio.Event()

        async def pool_close():
            calls.append("pool")
            in_pool.set()
            await asyncio.Event().wait()

        async def http_close():
            calls.append("http")

        async def session_close():
            calls.append("session")

        task = asyncio.create_task(main_cleanup(
            SimpleNamespace(close=pool_close), SimpleNamespace(close=http_close),
            SimpleNamespace(close=session_close), calls,
        ))
        try:
            await asyncio.wait_for(in_pool.wait(), 1)
            task.cancel()
            done, _ = await asyncio.wait({task}, timeout=1)
            assert task in done and task.cancelled()
            assert calls == ["worker", "background", "drain", "pool", "http", "session"]
        finally:
            if not task.done():
                task.cancel()
                await asyncio.wait({task}, timeout=1)

    asyncio.run(scenario())


@pytest.mark.parametrize("phase_name", ["worker", "background", "drain"])
def test_cancelled_cleanup_phase_does_not_skip_other_phases(phase_name, caplog):
    calls = []
    cancelled = asyncio.CancelledError("first cleanup cancellation")

    async def cancel_phase():
        raise cancelled

    def resource(name):
        async def close():
            calls.append(name)
            if name == "http":
                raise OSError("synthetic resource failure")
        return SimpleNamespace(close=close)

    cleanup = main_cleanup(resource("pool"), resource("http"), resource("session"), calls,
                           phase_actions={phase_name: cancel_phase})
    with pytest.raises(asyncio.CancelledError) as caught:
        asyncio.run(cleanup)
    assert caught.value is cancelled
    assert calls == ["worker", "background", "drain", "pool", "http", "session"]
    assert "OSError" in caplog.text
    assert "synthetic resource failure" not in caplog.text


def test_second_direct_task_cancel_during_cleanup_preserves_the_rest_of_shutdown():
    async def scenario():
        calls = []
        started = asyncio.Event()
        in_background = asyncio.Event()

        async def background():
            in_background.set()
            await asyncio.Event().wait()

        def resource(name):
            async def close():
                calls.append(name)
            return SimpleNamespace(close=close)

        async def owner():
            try:
                started.set()
                await asyncio.Event().wait()
            finally:
                await main_cleanup(resource("pool"), resource("http"), resource("session"), calls,
                                   phase_actions={"background": background})

        task = asyncio.create_task(owner())
        try:
            await asyncio.wait_for(started.wait(), 1)
            task.cancel()
            await asyncio.wait_for(in_background.wait(), 1)
            task.cancel()
            done, _ = await asyncio.wait({task}, timeout=1)
            assert task in done and task.cancelled()
            assert calls == ["worker", "background", "drain", "pool", "http", "session"]
        finally:
            if not task.done():
                task.cancel()
                await asyncio.wait({task}, timeout=1)

    asyncio.run(scenario())


@pytest.mark.parametrize("from_main_body", [False, True])
def test_diagnostic_failure_and_close_failure_do_not_mask_shutdown_cancel(from_main_body):
    calls = []
    original = asyncio.CancelledError("first cancellation")

    async def cancel():
        raise original

    def resource(name):
        async def close():
            calls.append(name)
            if name in {"pool", "http"}:
                raise OSError("synthetic-private-close-details")
        return SimpleNamespace(close=close)

    def failing_warning(*_args, **_kwargs):
        raise ValueError("synthetic logger failure")

    task = main_cleanup(
        resource("pool"), resource("http"), resource("session"), calls,
        phase_actions=None if from_main_body else {"drain": cancel},
        logger=SimpleNamespace(warning=failing_warning),
        body_error=original if from_main_body else None,
    )
    with pytest.raises(asyncio.CancelledError) as caught:
        asyncio.run(task)
    assert caught.value is original
    assert calls == ["worker", "background", "drain", "pool", "http", "session"]
