"""start-all.sh передаёт SIGTERM и tg-manager, и ассистенту.

Дефект: скрипт делал `exec python main.py`, а цикл ассистента в фоне сигнала
не получал: его добивал SIGKILL, и `while true` успевал перезапустить
ассистента посреди остановки контейнера. Проверка — настоящим bash и
настоящими процессами-заглушками вместо обоих ботов.
"""
from __future__ import annotations

import os
import pathlib
import signal
import subprocess
import sys
import textwrap
import time

REPO = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = REPO / "start-all.sh"

_CHILD = textwrap.dedent("""
    import pathlib, signal, sys, time
    out = pathlib.Path(sys.argv[1])
    with out.open("a") as f:
        f.write("started\\n")
    def stop(*_):
        with out.open("a") as f:
            f.write("sigterm\\n")
        sys.exit(int(sys.argv[2]))
    signal.signal(signal.SIGTERM, stop)
    while True:
        time.sleep(0.05)
""")


def _start(tmp_path: pathlib.Path, main_rc: int = 0):
    child = tmp_path / "child.py"
    child.write_text(_CHILD)
    pkg = tmp_path / "assistant_home" / "assistant"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "__main__.py").write_text(
        f"import runpy, sys\nsys.argv = ['c', {str(tmp_path / 'assistant.log')!r}, '0']\n"
        f"runpy.run_path({str(child)!r}, run_name='__main__')\n")
    env = dict(os.environ,
               ASSISTANT_DIR=str(tmp_path / "assistant_home"),
               ASSISTANT_PYTHON=sys.executable,
               APP_DIR=str(tmp_path),
               MAIN_CMD=f"{sys.executable} {child} {tmp_path / 'main.log'} {main_rc}",
               ASSISTANT_RESTART_DELAY="0.2")
    proc = subprocess.Popen(["bash", str(SCRIPT)], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    deadline = time.time() + 15
    while time.time() < deadline:
        if (tmp_path / "main.log").exists() and (tmp_path / "assistant.log").exists():
            break
        time.sleep(0.05)
    return proc


def _lines(path: pathlib.Path) -> list[str]:
    return path.read_text().split() if path.exists() else []


def test_sigterm_reaches_both_bots_and_assistant_is_not_restarted(tmp_path):
    proc = _start(tmp_path, main_rc=0)
    proc.send_signal(signal.SIGTERM)
    out, _ = proc.communicate(timeout=20)
    time.sleep(0.5)
    assert _lines(tmp_path / "main.log") == ["started", "sigterm"], out
    assert _lines(tmp_path / "assistant.log") == ["started", "sigterm"], (
        f"ассистент не получил SIGTERM или был перезапущен во время остановки\n{out}")
    assert proc.returncode == 0, out


def test_exit_code_of_tg_manager_is_the_container_exit_code(tmp_path):
    proc = _start(tmp_path, main_rc=3)
    proc.send_signal(signal.SIGTERM)
    proc.communicate(timeout=20)
    assert proc.returncode == 3
