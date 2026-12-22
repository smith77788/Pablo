"""Операция не падает «Все аккаунты заняты», пока флот только греется.

Жалоба владельца (06.12.2026, операция #987 «Global Presence — каналы»):
операции получали «Все аккаунты заняты другой операцией — попробуйте позже»,
хотя флот был свободен и стоял лишь на постоянном пассивном прогреве.

Причина: прогрев берёт аккаунт тем же арбитром, что и операции, и держит его
весь дневной прогон — с паузами 30–90 с и снами по 5–30 минут, — а операции
с отказным захватом (`try_claim_accounts`) не ждали ни секунды и прогрев не
просил уступить. Повтор каждые 90 с, через 20 минут — провал.

Теперь:
  * операция, которой отказали, оставляет СПРОС на аккаунты и, не получив
    ничего, ждёт фоновых держателей (до `_BG_HOLD_WAIT_S`);
  * прогрев видит спрос перед захватом и в каждой паузе и уступает сессию;
  * Global Presence не проваливает цели аккаунта, занятого другой
    операцией, а оставляет их ждать;
  * экран завершённой операции не показывает устаревшую причину ожидания
    флота как «Ошибку».
"""
from __future__ import annotations

import ast
import asyncio
import contextvars
import os
import sqlite3

import pytest
import services.op_worker as ow
from services import account_warmer, op_status

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    saved_pool = ow._db_pool
    saved_in_use = set(ow._accounts_in_use)
    saved_locks = {k: set(v) for k, v in ow._operation_account_locks.items()}
    saved_shares = dict(ow._op_shares)
    ow._db_pool = None
    ow._accounts_in_use.clear()
    ow._operation_account_locks.clear()
    ow._op_shares.clear()
    ow._op_account_demand.clear()
    monkeypatch.setattr(ow, "_BG_HOLD_POLL_S", 0.02)
    monkeypatch.setattr(account_warmer, "_YIELD_POLL_S", 0.02)
    try:
        yield
    finally:
        ow._db_pool = saved_pool
        ow._accounts_in_use.clear()
        ow._accounts_in_use.update(saved_in_use)
        ow._operation_account_locks.clear()
        ow._operation_account_locks.update(saved_locks)
        ow._op_shares.clear()
        ow._op_shares.update(saved_shares)
        ow._op_account_demand.clear()


async def _passive_warmup(acc_id: int, pause_s: float) -> bool:
    """Прогрев как в account_warmer: держит аккаунт и спит паузами."""
    assert await ow.try_claim_account(acc_id)
    try:
        return await account_warmer._pause_or_yield(acc_id, pause_s)
    finally:
        await ow.release_accounts([acc_id])


def _spawn_background(coro):
    # Фоновый цикл живёт вне операции: свой пустой контекст, как у прогрева.
    return asyncio.get_running_loop().create_task(coro, context=contextvars.Context())


@pytest.mark.parametrize("shared", [False, True])
def test_operation_gets_account_that_passive_warmup_was_holding(monkeypatch, shared):
    monkeypatch.setattr(ow, "shared_ops_mode", lambda *a, **k: shared)
    monkeypatch.setattr(ow, "_BG_HOLD_WAIT_S", 5.0)

    async def scenario():
        warm = _spawn_background(_passive_warmup(77, pause_s=600))
        await asyncio.sleep(0.05)
        assert 77 in ow._accounts_in_use  # прогрев держит сессию

        async def op():
            ow._current_op.set(987)
            return await ow.try_claim_accounts([77])

        claimed = await asyncio.wait_for(op(), timeout=3)
        yielded = await asyncio.wait_for(warm, timeout=3)
        return claimed, yielded

    claimed, yielded = asyncio.run(scenario())
    assert yielded is True, "прогрев не уступил сессию ждущей операции"
    assert claimed == [77], "операция получила «все заняты», хотя флот только грелся"


def test_waiting_does_not_hang_when_another_operation_holds_the_account(monkeypatch):
    monkeypatch.setattr(ow, "shared_ops_mode", lambda *a, **k: False)
    monkeypatch.setattr(ow, "_BG_HOLD_WAIT_S", 30.0)
    ow._accounts_in_use.add(5)
    ow._operation_account_locks[111] = {5}  # держит другая операция

    async def op():
        ow._current_op.set(222)
        return await ow.try_claim_accounts([5])

    loop_start = asyncio.run(asyncio.wait_for(op(), timeout=2))
    assert loop_start == []


def test_background_claim_leaves_no_demand_and_does_not_wait(monkeypatch):
    monkeypatch.setattr(ow, "_BG_HOLD_WAIT_S", 30.0)
    ow._accounts_in_use.add(9)
    assert asyncio.run(asyncio.wait_for(ow.try_claim_accounts([9]), timeout=1)) == []
    assert not ow.account_wanted_by_operation(9)


def test_demand_expires(monkeypatch):
    ow._note_op_demand([3])
    assert ow.account_wanted_by_operation(3)
    ow._op_account_demand[3] = 0.0  # срок вышел
    assert not ow.account_wanted_by_operation(3)


def test_warmup_pause_runs_full_length_without_demand():
    assert asyncio.run(account_warmer._pause_or_yield(41, 0.1)) is False


def test_warmup_pause_breaks_on_demand():
    ow._note_op_demand([42])
    assert asyncio.run(asyncio.wait_for(account_warmer._pause_or_yield(42, 600), 1)) is True


def _func_src(rel: str, name: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
        src = fh.read()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return "\n".join(src.split("\n")[node.lineno - 1:node.end_lineno])
    raise AssertionError(f"{name} не найдена в {rel}")


def test_warmup_paths_sleep_through_the_yielding_pause():
    """Оба пути прогрева спят через _pause_or_yield и спрашивают спрос до захвата."""
    daily = _func_src("services/account_warmer.py", "_run_daily_warmup_impl")
    session = _func_src("services/account_warmer.py", "_run_warmup_session_impl")
    assert "await asyncio.sleep(base_pause)" not in daily
    assert "_pause_or_yield(account_id, base_pause)" in daily
    assert daily.index("_wanted_by_operation(account_id)") < daily.index("try_claim_daily_background")
    assert "asyncio.sleep(random.uniform(300, 1800))" not in session
    assert "_pause_or_yield(acc_id, _gap)" in session
    assert session.index("_wanted_by_operation(acc_id)") < session.index("try_claim_account(acc_id)")


def test_global_presence_defers_targets_of_busy_accounts_instead_of_failing():
    src = _func_src("services/op_drivers/presence.py", "_exec_global_presence_channel")
    assert "claim_background_held(" in src
    busy = src.index("int(acc_id) in _busy_ids")
    failed = src.index('"Аккаунт недоступен"')
    assert busy < failed, "цели занятого аккаунта снова проваливаются «Аккаунт недоступен»"
    assert "if _deferred_busy:" in src


def _reason(status: str, last_error: str | None, error_msg: str | None = None):
    """Вычислить sql_error_reason на настоящем SQL-движке (sqlite понимает
    CASE/COALESCE/NULLIF/LIKE/->> так же, как Postgres в этом выражении)."""
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE q(status TEXT, error_msg TEXT, last_error TEXT, result TEXT)")
    db.execute("INSERT INTO q VALUES (?,?,?,NULL)", (status, error_msg, last_error))
    return db.execute(f"SELECT {op_status.sql_error_reason()} FROM q").fetchone()[0]


BUSY = "Все аккаунты заняты другой операцией — попробуйте позже"


def test_finished_operation_does_not_show_stale_fleet_wait_as_error():
    # Операция #987: дождалась флота, создала канал, отменена владельцем.
    assert _reason("cancelled", BUSY) is None
    assert _reason("done", "⏳ Аккаунт занят другой операцией — попробуйте позже") is None
    assert _reason("partial", BUSY) is None


def test_fleet_wait_reason_still_visible_while_waiting_and_on_real_starvation():
    assert _reason("pending", BUSY) == BUSY
    starved = "Не удалось начать работу за 21 мин: " + BUSY
    assert _reason("failed", BUSY, error_msg=starved) == starved
    # Чужие причины у завершённой операции не прячем.
    assert _reason("partial", "FloodWait 300 с") == "FloodWait 300 с"


def test_shared_claim_door_also_makes_warmup_yield(monkeypatch):
    """Общая дверь захвата ждала фон 45 с, но спроса не оставляла: прогрев
    держал сессию весь прогон, и ожидание почти никогда не дожидалось."""
    monkeypatch.setattr(ow, "shared_ops_mode", lambda *a, **k: False)
    monkeypatch.setattr(ow, "_BG_HOLD_WAIT_S", 5.0)

    async def scenario():
        warm = _spawn_background(_passive_warmup(88, pause_s=600))
        await asyncio.sleep(0.05)

        async def op():
            ow._current_op.set(990)
            return await ow._claim_available_accounts(990, [{"id": 88}, {"id": 89}])

        rows = await asyncio.wait_for(op(), timeout=3)
        return [r["id"] for r in rows], await asyncio.wait_for(warm, timeout=3)

    ids, yielded = asyncio.run(scenario())
    assert yielded is True
    assert sorted(ids) == [88, 89]


def test_resource_activity_session_yields_too():
    src = _func_src("services/activity_engine.py", "run_resource_activity_session")
    assert "account_wanted_by_operation(int(acc_id))" in src
    assert "_pause_or_yield(acc_id," in src


def test_warmup_breaks_off_an_action_in_flight():
    """Владелец: «прогрев должен моментально уступать аккаунты операциям».
    Шаг прогрева идёт секунды; спрос операции обрывает его, а не ждёт конца."""
    cancelled = []

    async def long_action():
        try:
            await asyncio.sleep(600)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise
        return True, "x"

    async def scenario():
        async def demand_soon():
            await asyncio.sleep(0.05)
            ow._note_op_demand([55])
        asyncio.get_running_loop().create_task(demand_soon())
        return await asyncio.wait_for(account_warmer._act_or_yield(55, long_action()), 1)

    assert asyncio.run(scenario()) == (None, True)
    assert cancelled == [True]


def test_warmup_action_result_passes_through_without_demand():
    async def quick():
        return True, "@chan"
    assert asyncio.run(account_warmer._act_or_yield(56, quick())) == ((True, "@chan"), False)


def test_every_warmup_wait_in_a_held_session_can_be_interrupted():
    """Внутри удержания сессии у прогрева не осталось голых снов: ни паузы
    между шагами, ни «человеческой» задержки, ни флуд-паузы."""
    for name in ("_run_daily_warmup_impl", "_run_warmup_session_impl"):
        src = _func_src("services/account_warmer.py", name)
        held = src[src.index("try_claim"):]
        held = held[:held.rindex("release_accounts")]
        # Единственный законный: секунда между повторами записи о бане
        # аккаунта — сессия уже мертва, и операции он не нужен.
        held = held.replace("await asyncio.sleep(1)\n", "")
        assert "await asyncio.sleep(" not in held, f"{name}: голый сон под захватом"
        assert "_act_or_yield(" in held, f"{name}: шаг прогрева не обрывается спросом"
