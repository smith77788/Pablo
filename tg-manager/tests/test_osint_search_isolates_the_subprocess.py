"""Поиск blackbird не получает секретов и не оставляет процессов-сирот.

Дефекты services/osint_search.py:
  * сторонний OSINT-процесс (ходит на ~600 сайтов и сам обновляет список
    сайтов из интернета) запускался с ПОЛНЫМ окружением продукта:
    BOT_TOKEN, DATABASE_URL, TOKEN_ENCRYPTION_KEY, ключи ИИ;
  * остановка убивала только `python -m pablo_blackbird`, а его ребёнок
    (`blackbird.py`) оставался жить до 600 с, держа файловую блокировку:
    следующие поиски ждали, процессы копились.

Проверка настоящими процессами: вместо модуля — скрипт-заглушка, который
записывает своё окружение и запускает долгоживущего «внука».
"""
from __future__ import annotations

import asyncio
import json
import os
import pathlib
import sys
import textwrap
import time

import pytest

from services import osint_search

_FAKE = textwrap.dedent("""
    import json, os, subprocess, sys, time
    out = os.environ["OSINT_TEST_OUT"]
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    with open(out, "w") as f:
        json.dump({"env": dict(os.environ), "grandchild": child.pid}, f)
    time.sleep(120)
""")


@pytest.fixture
def fake_module(tmp_path, monkeypatch):
    mod = tmp_path / "bb"
    (mod / "pablo_blackbird").mkdir(parents=True)
    (mod / "pablo_blackbird" / "__init__.py").write_text("")
    (mod / "pablo_blackbird" / "__main__.py").write_text(_FAKE)
    out = tmp_path / "out.json"
    monkeypatch.setenv("BLACKBIRD_DIR", str(mod))
    monkeypatch.setenv("BLACKBIRD_PYTHON", sys.executable)
    monkeypatch.setenv("OSINT_TEST_OUT", str(out))
    monkeypatch.setenv("BOT_TOKEN", "1234567890:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw")
    monkeypatch.setenv("DATABASE_URL", "postgresql://app:s3cr3t@db/infra")
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", "vault-key-must-not-leak")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-api03-secret")
    monkeypatch.setattr(osint_search, "_CANCEL_POLL_S", 0.1)
    monkeypatch.setattr(osint_search, "_PASS_ENV", getattr(osint_search, "_PASS_ENV", frozenset()) | {"OSINT_TEST_OUT"},
                        raising=False)
    return out


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().split()[2] != "Z"
    except OSError:
        return False


def _stopped_search(out: pathlib.Path) -> dict:
    async def stop_when_started():
        return out.exists()

    result = asyncio.run(osint_search.run_search(
        "username", "someone", should_stop=stop_when_started, timeout_s=30))
    assert result is None
    return json.loads(out.read_text())


def test_secrets_are_not_passed_to_the_search_process(fake_module):
    env = _stopped_search(fake_module)["env"]
    for name in ("BOT_TOKEN", "DATABASE_URL", "TOKEN_ENCRYPTION_KEY", "ANTHROPIC_API_KEY"):
        assert name not in env, f"{name} утёк в сторонний процесс поиска"
    assert env.get("PYTHONIOENCODING") == "utf-8"
    assert env.get("BLACKBIRD_WORKDIR")


def test_stopping_the_search_kills_the_whole_process_tree(fake_module):
    grandchild = _stopped_search(fake_module)["grandchild"]
    deadline = time.time() + 5
    while time.time() < deadline and _alive(grandchild):
        time.sleep(0.1)
    alive = _alive(grandchild)
    if alive:
        os.kill(grandchild, 9)
    assert not alive, "внук поиска пережил остановку и держит блокировку"
