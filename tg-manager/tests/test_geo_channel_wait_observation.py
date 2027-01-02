"""Execute the Geo between-target wait with a synthetic clock."""
import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace

from tests.worker_source import worker_source

SRC = Path(__file__).resolve().parents[1] / "services" / "op_worker.py"


def test_geo_between_target_wait_preserves_pacing_and_hears_cancel(monkeypatch):
    from services import op_worker

    tree = ast.parse(worker_source())
    fn = next(n for n in tree.body if getattr(n, "name", "") == "_exec_global_presence_channel")
    end = next(n for n in ast.walk(fn) if isinstance(n, ast.If) and ast.unparse(n.test) == "i < total - 1")
    probe = ast.parse("async def run():\n    pass")
    probe.body[0].body = end.body
    code = compile(ast.fix_missing_locations(probe), str(SRC), "exec")
    async def trial(cancel):
        slept = []
        async def sleep(seconds):
            slept.append(seconds)
        async def governor(pool, owner, seconds):
            return seconds * 2
        async def poll(pool, op_id, seconds, label):
            await sleep(5 if cancel else seconds)
            return slept[-1]
        monkeypatch.setattr(op_worker, "_pause_watching_for_cancel", poll)
        monkeypatch.setattr(op_worker, "declare_op_pause", lambda *args: None)
        env = dict(
            i=0, total=25, op_id=42, owner_id=23, pool=object(), created_count=1, failed_count=0,
            session_simulator=SimpleNamespace(time_of_day_factor=lambda: 4, chaos_factor=lambda *a: 1),
            random=SimpleNamespace(uniform=lambda *a: 60), asyncio=SimpleNamespace(sleep=sleep),
            _governed_delay=governor, cancellable_pause=op_worker.cancellable_pause, log=op_worker.log,
        )
        exec(code, env)
        await env["run"]()
        return slept
    assert asyncio.run(trial(False)) == [480]
    assert asyncio.run(trial(True)) == [5]
