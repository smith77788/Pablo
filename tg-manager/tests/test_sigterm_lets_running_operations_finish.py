"""SIGTERM даёт текущим операциям доработать, а не обрывает их все сразу.

Дефект: main.py превращал SIGTERM в KeyboardInterrupt. Исключение выходит из
цикла событий, и `asyncio.run` при закрытии отменяет ВСЕ задачи одновременно
с главной. К первой строке `finally` в main() задача операции уже отменена,
поэтому окно `op_worker.shutdown(grace_s=10)` «дождаться, пока операция
доработает сама» не открывалось ни на одном деплое.

Проверка — настоящим процессом и настоящим сигналом: в одном процессе с
pytest ни доставку сигнала, ни закрытие `asyncio.run` не воспроизвести.
"""
from __future__ import annotations

import ast
import pathlib
import signal
import subprocess
import sys
import textwrap
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]

_PROGRAM = textwrap.dedent("""
    import asyncio, sys
    sys.path.insert(0, {root!r})
    from core.runtime import shutdown

    stop = asyncio.Event()

    async def operation():
        # Операция сворачивается сама, когда уборка попросит (как
        # исполнители по флагу _shutting_down), а не по отмене.
        await stop.wait()
        await asyncio.sleep(0.05)
        print("operation: finished its step", flush=True)

    async def main():
        op = asyncio.create_task(operation())
        print("ready", flush=True)
        try:
            await asyncio.sleep(60)
        finally:
            print(f"finally: operation cancelled={{op.cancelling() > 0 or op.cancelled()}}",
                  flush=True)
            stop.set()
            await asyncio.wait_for(op, timeout=5)
            print("finally: drained", flush=True)

    print(f"stopped_by_signal={{shutdown.run(main)}}", flush=True)
""")


def _run_and_signal(sig: signal.Signals, times: int = 1) -> tuple[int, str]:
    proc = subprocess.Popen(
        [sys.executable, "-c", _PROGRAM.format(root=str(ROOT))],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    assert proc.stdout is not None
    assert proc.stdout.readline().strip() == "ready"
    for _ in range(times):
        proc.send_signal(sig)
        time.sleep(0.01)
    out, _ = proc.communicate(timeout=20)
    return proc.returncode, out


def test_sigterm_does_not_cancel_running_operations_before_cleanup():
    code, out = _run_and_signal(signal.SIGTERM)
    assert code == 0, out
    assert "finally: operation cancelled=False" in out, (
        "к началу уборки операция уже отменена: окно grace_s в "
        f"op_worker.shutdown не работает\n{out}")
    assert "operation: finished its step" in out
    assert "finally: drained" in out
    assert "stopped_by_signal=True" in out
    assert "KeyboardInterrupt" not in out and "Traceback" not in out, out


def test_repeated_signal_does_not_abort_cleanup():
    code, out = _run_and_signal(signal.SIGTERM, times=3)
    assert code == 0, out
    assert "finally: drained" in out, out


def test_sigint_is_handled_the_same_way():
    code, out = _run_and_signal(signal.SIGINT)
    assert code == 0, out
    assert "finally: operation cancelled=False" in out, out


def test_main_uses_cooperative_shutdown_not_keyboard_interrupt():
    """main.py входит через core.runtime.shutdown и не поднимает KeyboardInterrupt."""
    tree = ast.parse((ROOT / "main.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Name):
            assert node.exc.id != "KeyboardInterrupt", (
                f"main.py:{node.lineno}: сигнал снова превращается в KeyboardInterrupt")
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "signal" and getattr(node.func.value, "id", "") == "signal"):
            raise AssertionError(f"main.py:{node.lineno}: signal.signal вместо обработчика цикла")
    src = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "from core.runtime import shutdown" in src
    assert "shutdown.run(main)" in src


def test_platform_waits_long_enough_for_the_cleanup():
    """Между SIGTERM и SIGKILL Railway обязан дать уборке время.

    Уборка: до 10 с операциям доработать, 2 с на свёртку отменённых, до 15 с
    на закрытие общих подключений, затем фоновые записи. Без явного
    drainingSeconds время задаёт платформа, и уборка обрывается SIGKILL.
    """
    import json

    for path in (ROOT / "railway.json", ROOT.parent / "railway.json"):
        deploy = json.loads(path.read_text(encoding="utf-8"))["deploy"]
        assert int(deploy.get("drainingSeconds") or 0) >= 40, path
