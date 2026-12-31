"""Темп флота учится на настоящих флудах, а не разгоняется во время шторма.

ЧТО БЫЛО СЛОМАНО. `pacing_engine` (общий множитель темпа флота, schema_v263)
получал исходы ТОЛЬКО одной строкой на операцию из op_worker, и флаг флуда
ставился только на пути, где операция упала исключением. Обычная массовая
операция ловит FloodWait внутри исполнителя, сама его переживает и
заканчивается `done`/`partial` — в окно уходил «успех без флуда». При ≥90%
таких «успехов» множитель становился 0.8: флот УСКОРЯЛСЯ ровно тогда, когда
Telegram раздавал FloodWait десятками.

Вторая половина той же ошибки — ключи. Окно писалось с `action_type=op_type`
(`bulk_join`, `mass_invite`), а читалось `recommended_delay(acc, "join")` /
`"invite"`; ветка «множитель по типу действия» не совпадала ни разу.

Теперь каждый настоящий FloodWait и каждое успешное действие, которые и так
проходят через `flood_engine.record_flood` / `record_success`, попадают в окно
с тем же типом действия, по которому окно спрашивают. Собственная пауза
предохранителя темпа (pace_guard) флудом Telegram не считается.
"""
from __future__ import annotations

import asyncio
import os
import time

import pytest


@pytest.fixture
def engine(monkeypatch):
    from services import pacing_engine as pe

    eng = pe.PacingEngine()
    monkeypatch.setattr(pe, "_engine", eng)
    return eng


@pytest.fixture
def no_self_pause(monkeypatch):
    from services import flood_engine as fe

    monkeypatch.setattr(fe, "_pace_self_imposed", lambda _acc: None)


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def test_флуд_вступления_попадает_в_окно_темпа_под_тем_же_ключом(engine, no_self_pause):
    from services import flood_engine as fe

    async def go():
        for acc in range(910_001, 910_013):
            await fe.record_flood(None, acc, 30, action_type="join")
        for acc in range(910_020, 910_028):
            await fe.record_success(acc, "join")

    _run(go())
    # 12 флудов из 20 действий вступления — шторм.
    assert engine.get_multiplier("join") >= 2.5
    typed = [r for r in engine._window(50) if r["type"] == "join"]
    assert len(typed) == 20


def test_шторм_внутри_операций_не_разгоняет_флот(engine, no_self_pause):
    """Операции «успешны» (исполнитель пережил флуды), но внутри — флуды.
    Раньше окно видело только успехи операций и давало 0.8."""
    from services import flood_engine as fe

    async def go():
        for _ in range(30):
            # op_worker: одна строка на завершённую операцию
            engine.record_result(success=True, action_type="bulk_join")
        for acc in range(910_101, 910_104):
            await fe.record_flood(None, acc, 20, action_type="join")

    _run(go())
    assert engine.get_multiplier() >= 1.0, "флот ускоряется во время флудов"
    assert engine.get_multiplier("join") >= 1.0


def test_пауза_нашего_предохранителя_не_флуд_telegram(engine, monkeypatch):
    from services import flood_engine as fe

    monkeypatch.setattr(fe, "_pace_self_imposed", lambda _acc: "hourly_cap")

    async def go():
        for acc in range(910_201, 910_221):
            await fe.record_flood(None, acc, 60, action_type="join")

    _run(go())
    assert [r for r in engine._window(50) if r["flood"]] == []


def test_флуд_удара_с_пометкой_peer_flood_считается_ударом(engine, no_self_pause):
    from services import flood_engine as fe

    async def go():
        for acc in range(910_301, 910_315):
            await fe.record_flood(None, acc, 60, action_type="mini_strike_peer_flood")

    _run(go())
    assert engine.get_multiplier("strike") >= 2.5


def test_чистое_окно_по_прежнему_разгоняет(engine):
    for _ in range(30):
        engine.record_result(success=True, action_type="join")
    assert engine.get_multiplier("join") < 1.0


def test_один_флуд_в_окне_отменяет_разгон(engine):
    for _ in range(40):
        engine.record_result(success=True, action_type="join")
    engine.record_result(success=False, is_flood=True, action_type="join")
    assert engine.get_multiplier("join") == 1.0


@pytest.mark.skipif(not os.getenv("INFRAGRAM_TEST_DSN"),
                    reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")
def test_окно_из_базы_берёт_только_свежие_исходы(engine):
    """Окно в 100 строк без отсечки по времени держало флуды двухдневной
    давности: флот, простоявший сутки, стартовал «в шторм», а исходы,
    которых давно нет, решали темп сегодняшних операций."""
    import asyncpg

    from services import pacing_store

    marker = f"test-fresh-{time.time_ns()}"

    async def go():
        conn = await asyncpg.connect(os.environ["INFRAGRAM_TEST_DSN"])
        try:
            await conn.execute("DELETE FROM fleet_pacing_events")
            await conn.execute(
                """INSERT INTO fleet_pacing_events(created_at, action_type, ok, flood, ban, worker_id)
                   SELECT now() - INTERVAL '30 hours', 'join', FALSE, TRUE, FALSE, $1
                     FROM generate_series(1, 40)""", marker)
            await conn.execute(
                """INSERT INTO fleet_pacing_events(created_at, action_type, ok, flood, ban, worker_id)
                   SELECT now() - INTERVAL '5 minutes', 'join', TRUE, FALSE, FALSE, $1
                     FROM generate_series(1, 12)""", marker)
            got = await pacing_store.pull_window(conn)
            return got
        finally:
            await conn.execute("DELETE FROM fleet_pacing_events WHERE worker_id=$1", marker)
            await conn.close()

    got = _run(go())
    assert got == 12
    assert not any(r["flood"] for r in engine._window(50))
