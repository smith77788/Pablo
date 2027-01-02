"""Учение восстановления и упаковка бэкапа не держат цикл событий.

Прод 01.01.2027: «Цикл событий стоит уже 2.0 с — весь процесс (бот, мини-апп,
операции) не отвечает» со стеком run_backup_loop → run_backup_once →
restore_drill → _archive_columns → _csv_columns. Распаковка архива и разбор
CSV шли прямо в цикле событий каждые несколько часов.
"""
from __future__ import annotations

import asyncio
import time

import pytest

from services import db_backup


async def _ticks_while(coro) -> int:
    ticks = 0
    done = False

    async def ticker():
        nonlocal ticks
        while not done:
            await asyncio.sleep(0.01)
            ticks += 1

    t = asyncio.create_task(ticker())
    try:
        await coro
    except ValueError:
        pass
    finally:
        done = True
        await t
    return ticks


def test_restore_drill_parses_the_archive_off_the_loop(monkeypatch):
    def slow_parse(_archive):
        time.sleep(0.3)        # как разбор большого архива
        raise ValueError("стоп после разбора")
    monkeypatch.setattr(db_backup, "parse_archive", slow_parse)
    ticks = asyncio.run(_ticks_while(db_backup.restore_drill(None, b"x")))
    assert ticks >= 10, f"цикл событий стоял, пока разбирался архив (тиков: {ticks})"


def test_payload_check_runs_off_the_loop(monkeypatch):
    def slow_verify(_payload, _archive):
        time.sleep(0.3)
        raise ValueError("архив не прошёл проверку")

    async def archive(_pool):
        return b"archive"
    monkeypatch.setattr(db_backup, "backup_chat_id", lambda: 1)
    monkeypatch.setattr(db_backup, "create_archive", archive)
    monkeypatch.setattr(db_backup, "_encrypt_enabled", lambda: False)
    monkeypatch.setattr(db_backup, "verify_payload", slow_verify)
    result = {}

    async def run():
        result.update(await db_backup.run_backup_once(None, None))
    ticks = asyncio.run(_ticks_while(run()))
    assert result.get("ok") is False
    assert ticks >= 10, f"цикл событий стоял на проверке архива (тиков: {ticks})"


@pytest.mark.parametrize("name", ["encrypt_archive", "verify_payload", "_csv_rows"])
def test_heavy_steps_are_sent_to_a_thread(name):
    import inspect
    assert f"to_thread({name}" in inspect.getsource(db_backup)
