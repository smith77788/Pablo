"""A stopped auto-responder must not leave its three sweeps on a closed pool.

Execute the actual lifecycle functions without importing Telegram or using a
live account. Child tasks stand in for the independently running services.
"""
import ast
import asyncio
import logging
from pathlib import Path

import pytest


def _lifecycle(namespace):
    path = Path(__file__).resolve().parents[1] / "services" / "auto_responder.py"
    tree = ast.parse(path.read_text())
    # Preserve the production function bodies and cancellation behavior;
    # avoid DB and bot imports in this narrow lifecycle test.
    functions = [n for n in tree.body if isinstance(n, ast.AsyncFunctionDef)
                 and n.name == "run"]
    tree = ast.Module(body=[ast.ImportFrom(module="__future__",
                                          names=[ast.alias(name="annotations")], level=0),
                            *functions], type_ignores=[])
    ast.fix_missing_locations(tree)
    exec(compile(tree, str(path), "exec"), namespace)
    return namespace["run"]


@pytest.mark.parametrize("repeat_cancel", [False, True])
def test_sweeps_are_joined_before_cancelled_parent_signals_pool_can_close(repeat_cancel):
    async def scenario():
        started = [asyncio.Event() for _ in range(3)]
        children = []
        finished = []
        pool_closed = False
        released = asyncio.Event()
        draining = asyncio.Event()

        async def child(i):
            children.append(asyncio.current_task())
            started[i].set()
            try:
                await asyncio.Event().wait()
            finally:
                draining.set()
                await released.wait()
                assert not pool_closed
                finished.append(i)

        async def poll_loop(*_args):
            await asyncio.Event().wait()

        namespace = dict(asyncio=asyncio, log=logging.getLogger(__name__),
                         run_inactivity_sweep=lambda *_: child(0),
                         run_sales_followup_sweep=lambda *_: child(1),
                         run_cloud_reconcile_sweep=lambda *_: child(2),
                         _run_poll_loop=poll_loop)
        parent = asyncio.create_task(_lifecycle(namespace)(object(), object()))
        try:
            await asyncio.wait_for(asyncio.gather(*(e.wait() for e in started)), 1)
            parent.cancel()
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            assert not parent.done(), "parent stopped while its child sweeps remained alive"
            await asyncio.wait_for(draining.wait(), 1)
            if repeat_cancel:
                parent.cancel()
                await asyncio.sleep(0)
                assert not parent.done(), "repeated cancel interrupted child cleanup"
            released.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(parent, 1)
            pool_closed = True
            assert sorted(finished) == [0, 1, 2]
            assert all(t.done() for t in children)
            assert all(namespace.get(k) is None for k in
                       ("_inactivity_sweep_task", "_sales_followup_task", "_cloud_reconcile_task"))
        finally:
            released.set()
            pool_closed = False
            for task in [parent, *children]:
                if not task.done():
                    task.cancel()
            await asyncio.gather(parent, *children, return_exceptions=True)

    asyncio.run(scenario())


@pytest.mark.parametrize("failed", [False, True])
def test_parent_exit_joins_its_own_sweeps_without_relaunch(failed):
    async def scenario():
        starts = []
        children = []
        all_started = asyncio.Event()
        proceed = asyncio.Event()

        async def child(i):
            children.append(asyncio.current_task())
            starts.append(i)
            if len(starts) == 3:
                all_started.set()
            await asyncio.Event().wait()

        async def poll_loop(*_args):
            await proceed.wait()
            if failed:
                raise RuntimeError("synthetic failure")

        namespace = dict(asyncio=asyncio, log=logging.getLogger(__name__),
                         run_inactivity_sweep=lambda *_: child(0),
                         run_sales_followup_sweep=lambda *_: child(1),
                         run_cloud_reconcile_sweep=lambda *_: child(2),
                         _run_poll_loop=poll_loop)
        parent = asyncio.create_task(_lifecycle(namespace)(object(), object()))
        try:
            await asyncio.wait_for(all_started.wait(), 1)
            proceed.set()
            if failed:
                with pytest.raises(RuntimeError, match="synthetic failure"):
                    await asyncio.wait_for(parent, 1)
            else:
                await asyncio.wait_for(parent, 1)
            assert sorted(starts) == [0, 1, 2]
            assert all(t.done() for t in children)
        finally:
            for task in [parent, *children]:
                if not task.done():
                    task.cancel()
            await asyncio.gather(parent, *children, return_exceptions=True)

    asyncio.run(scenario())


@pytest.mark.parametrize("lose_leadership", [False, True])
def test_real_process_drain_waits_for_owned_sweep_cleanup(lose_leadership):
    """Use the actual leader wrapper and main's drain helper, on synthetic tasks."""
    root = Path(__file__).resolve().parents[1]
    def load(path, names, namespace):
        tree = ast.parse((root / path).read_text())
        nodes = [n for n in tree.body if isinstance(n, (ast.ClassDef, ast.AsyncFunctionDef))
                 and n.name in names]
        module = ast.Module(body=[ast.ImportFrom(module="__future__",
                             names=[ast.alias(name="annotations")], level=0), *nodes],
                            type_ignores=[])
        ast.fix_missing_locations(module)
        exec(compile(module, str(root / path), "exec"), namespace)

    async def scenario():
        entered = asyncio.Event()
        draining = asyncio.Event()
        finish = asyncio.Event()
        started = []
        cleanup = []
        children = []
        leader = True
        pool_closed = False
        alerts = []

        async def child(i):
            children.append(asyncio.current_task())
            started.append(i)
            if len(started) == 3:
                entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                draining.set()
                await finish.wait()
                assert not pool_closed
                cleanup.append(i)

        async def poll_loop(*_args):
            await asyncio.Event().wait()

        async def alert(*args):
            alerts.append(args)

        env = dict(asyncio=asyncio, log=logging.getLogger(__name__),
                   run_inactivity_sweep=lambda *_: child(0),
                   run_sales_followup_sweep=lambda *_: child(1),
                   run_cloud_reconcile_sweep=lambda *_: child(2),
                   _run_poll_loop=poll_loop, _RUNNING={}, _RESTART_REQUESTED={},
                   safe_alert=alert, esc=str)
        actual = _lifecycle(env)
        load("services/service_supervisor.py",
             {"_LeaderAdmissionLost", "supervise", "_supervise_loop", "supervise_while_leader"}, env)
        wrapper = asyncio.create_task(env["supervise_while_leader"](
            "synthetic_auto_responder", actual, object(), object(),
            is_leader=lambda: leader, poll_s=0.001))
        env["_BG_TASKS"] = {wrapper}
        load("main.py", {"_stop_background_loops"}, env)
        drain = None
        try:
            await asyncio.wait_for(entered.wait(), 1)
            if lose_leadership:
                leader = False
                await asyncio.wait_for(draining.wait(), 1)
                leader = True
            drain = asyncio.create_task(env["_stop_background_loops"](1.0))
            await asyncio.wait_for(draining.wait(), 1)
            wrapper.cancel()  # second cancellation must not kill sweep finalizers
            await asyncio.sleep(0)
            assert not drain.done() and not wrapper.done()
            finish.set()
            assert await asyncio.wait_for(drain, 1) == 1
            pool_closed = True
            assert sorted(cleanup) == [0, 1, 2]
            assert sorted(started) == [0, 1, 2]
            assert all(t.done() for t in children)
            assert not alerts
        finally:
            finish.set()
            pool_closed = False
            for task in [wrapper, *children] + ([drain] if drain else []):
                if not task.done():
                    task.cancel()
            await asyncio.gather(wrapper, *children, *([drain] if drain else []),
                                 return_exceptions=True)

    asyncio.run(scenario())


def test_partial_start_failure_closes_unowned_coroutine_and_joins_first():
    import inspect
    from types import SimpleNamespace

    async def scenario():
        created = []
        rejected = []

        def create_task(coro):
            if created:
                rejected.append(coro)
                raise RuntimeError("synthetic create failure")
            task = asyncio.create_task(coro)
            created.append(task)
            return task

        async def child(*_args):
            await asyncio.Event().wait()

        async def never_enter(*_args):
            raise AssertionError("cannot enter after failed startup")

        facade = SimpleNamespace(create_task=create_task, gather=asyncio.gather,
                                 shield=asyncio.shield, CancelledError=asyncio.CancelledError)
        env = dict(asyncio=facade, log=logging.getLogger(__name__),
                   run_inactivity_sweep=child, run_sales_followup_sweep=child,
                   run_cloud_reconcile_sweep=child, _run_poll_loop=never_enter,
                   _inactivity_sweep_task=None, _sales_followup_task=None,
                   _cloud_reconcile_task=None)
        with pytest.raises(RuntimeError, match="synthetic create failure"):
            await _lifecycle(env)(object(), object())
        assert len(created) == len(rejected) == 1
        assert created[0].done() and created[0].cancelled()
        assert inspect.getcoroutinestate(rejected[0]) == inspect.CORO_CLOSED
        assert all(env[k] is None for k in
                   ("_inactivity_sweep_task", "_sales_followup_task", "_cloud_reconcile_task"))

    asyncio.run(scenario())


def test_old_invocation_never_cancels_or_clears_new_invocation_tasks():
    async def scenario():
        children = {1: [], 2: []}
        started = {1: asyncio.Event(), 2: asyncio.Event()}

        async def child(pool, *_args):
            children[pool].append(asyncio.current_task())
            if len(children[pool]) == 3:
                started[pool].set()
            await asyncio.Event().wait()

        async def poll_loop(*_args):
            await asyncio.Event().wait()

        env = dict(asyncio=asyncio, log=logging.getLogger(__name__),
                   run_inactivity_sweep=child, run_sales_followup_sweep=child,
                   run_cloud_reconcile_sweep=child, _run_poll_loop=poll_loop)
        actual = _lifecycle(env)
        old = asyncio.create_task(actual(1, object()))
        new = None
        try:
            await asyncio.wait_for(started[1].wait(), 1)
            new = asyncio.create_task(actual(2, object()))
            await asyncio.wait_for(started[2].wait(), 1)
            old.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(old, 1)
            assert all(t.done() for t in children[1])
            assert all(not t.done() for t in children[2])
            assert [env[k] for k in ("_inactivity_sweep_task", "_sales_followup_task",
                                     "_cloud_reconcile_task")] == children[2]
        finally:
            tasks = [old, *([new] if new else []), *children[1], *children[2]]
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    asyncio.run(scenario())


def test_real_postgres_pool_receives_child_final_writes_before_parent_returns():
    """Disposable PostgreSQL: parent completion is the pool-close fence."""
    import os
    import uuid

    dsn = os.environ.get("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("isolated PostgreSQL DSN required")
    import asyncpg

    async def scenario():
        schema = "sweep_shutdown_" + uuid.uuid4().hex
        observer = await asyncpg.connect(dsn)
        pool = None
        parent = None
        children = []
        started = asyncio.Event()
        cleaned = asyncio.Event()
        release = asyncio.Event()
        try:
            await observer.execute(f'CREATE SCHEMA "{schema}"')
            await observer.execute(f'CREATE TABLE "{schema}".receipts (id integer PRIMARY KEY)')
            pool = await asyncpg.create_pool(dsn, min_size=1, max_size=3,
                                             server_settings={"search_path": schema})

            async def child(i):
                children.append(asyncio.current_task())
                if len(children) == 3:
                    started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cleaned.set()
                    await release.wait()
                    await pool.execute("INSERT INTO receipts VALUES($1)", i)

            async def poll_loop(*_args):
                await asyncio.Event().wait()

            env = dict(asyncio=asyncio, log=logging.getLogger(__name__),
                       run_inactivity_sweep=lambda *_: child(1),
                       run_sales_followup_sweep=lambda *_: child(2),
                       run_cloud_reconcile_sweep=lambda *_: child(3),
                       _run_poll_loop=poll_loop)
            parent = asyncio.create_task(_lifecycle(env)(pool, object()))
            await asyncio.wait_for(started.wait(), 2)
            parent.cancel()
            await asyncio.wait_for(cleaned.wait(), 2)
            parent.cancel()
            await asyncio.sleep(0)
            assert not parent.done()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(parent, 2)
            await pool.close()
            pool = None
            assert [r["id"] for r in await observer.fetch(
                f'SELECT id FROM "{schema}".receipts ORDER BY id')] == [1, 2, 3]
        finally:
            release.set()
            tasks = [*([parent] if parent else []), *children]
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if pool is not None:
                await pool.close()
            await observer.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
            await observer.close()

    asyncio.run(scenario())
