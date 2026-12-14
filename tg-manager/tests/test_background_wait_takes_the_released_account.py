"""Ожидание фонового аккаунта обязано его ЗАБРАТЬ, а не выйти с пустыми руками.

Гонка в `claim_background_held`: цикл ждал, пока аккаунт держит фон (прогрев /
призрак), и выходил, как только `_held_by_background_locked` стал False, — то
есть в ровно тот момент, когда его можно было захватить. Операция получала `[]`
и несла «аккаунты заняты», хотя фон уже уступил.

Страж: освобождение фона на глазах у ожидающего — тот же аккаунт уходит операции.
"""
from __future__ import annotations

import asyncio

import pytest


@pytest.mark.asyncio
async def test_waiter_takes_the_account_the_moment_background_yields(monkeypatch):
    from services import op_worker as w

    aid = 424242
    monkeypatch.setattr(w, "shared_ops_mode", lambda *_: False)
    monkeypatch.setattr(w, "_BG_HOLD_POLL_S", 0.01)
    monkeypatch.setattr(w, "_BG_HOLD_WAIT_S", 1.0)
    monkeypatch.setattr(w, "_db_pool", None)
    monkeypatch.setattr(w, "_owner_stopped_accounts", lambda *_: asyncio.sleep(0, result=set()))
    monkeypatch.setattr(w, "_db_claim", lambda ids, **_: asyncio.sleep(0, result=list(ids)))

    w._accounts_in_use.clear()
    w._operation_account_locks.clear()
    w._op_shares.clear()
    w._op_account_demand.clear()

    assert await w.try_claim_account(aid) is True
    # Первый захват фоном не считается арендой операции — его ждут именно так.
    assert w._held_by_background_locked(aid) is True

    token = w._current_op.set(99)
    try:
        task = asyncio.create_task(w.claim_background_held([aid], wait_s=1.0))
        # Дать ожидающему войти в цикл и один раз не захватить (ещё занят).
        await asyncio.sleep(0.03)
        assert not task.done()
        await w.release_accounts([aid])
        got = await asyncio.wait_for(task, 1.0)
        assert got == [aid], (
            "ожидающий не забрал аккаунт, который фон только что уступил")
    finally:
        w._current_op.reset(token)
        await w.release_accounts([aid])
        w._accounts_in_use.clear()
        w._operation_account_locks.clear()
        w._op_shares.clear()
        w._op_account_demand.clear()


@pytest.mark.asyncio
async def test_yield_gap_still_claims_after_a_missed_poll(monkeypatch):
    """Даже если опрос промахнулся мимо освобождения — следующий шаг забирает.

    Старый цикл: `if not waiting: break` после неудачного захвата. Фон уступил
    между опросами → ожидающий выходил с `[]`.
    """
    from services import op_worker as w

    aid = 424243
    monkeypatch.setattr(w, "shared_ops_mode", lambda *_: False)
    monkeypatch.setattr(w, "_BG_HOLD_POLL_S", 0.01)
    monkeypatch.setattr(w, "_BG_HOLD_WAIT_S", 1.0)
    monkeypatch.setattr(w, "_db_pool", None)
    monkeypatch.setattr(w, "_owner_stopped_accounts", lambda *_: asyncio.sleep(0, result=set()))

    w._accounts_in_use.clear()
    w._operation_account_locks.clear()
    w._op_shares.clear()
    w._op_account_demand.clear()
    w._accounts_in_use.add(aid)  # держит «фон», операции не отдан

    real_try = w._try_claim_accounts_now
    calls = {"n": 0}

    async def flaky_try(ids, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            # Фон уступил РОВНО в щели после неудачного опроса.
            w._accounts_in_use.discard(aid)
            return []
        return await real_try(ids, **kwargs)

    monkeypatch.setattr(w, "_try_claim_accounts_now", flaky_try)

    token = w._current_op.set(100)
    try:
        got = await asyncio.wait_for(w.claim_background_held([aid], wait_s=1.0), 1.0)
        assert got == [aid], f"ожидающий вышел с {got!r} после уступки фона"
        assert calls["n"] >= 2
    finally:
        w._current_op.reset(token)
        await w.release_accounts([aid])
        w._accounts_in_use.clear()
