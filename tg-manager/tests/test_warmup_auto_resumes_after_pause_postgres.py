"""Прогрев продолжается сам, когда пауза Telegram или ограничение прошли.

РАЗРЫВ. Движок останавливал план на длинном FloodWait и на spam-ограничении
(`_pause_plan(..., 'flood' | 'restricted')`), а продолжить его мог только
человек кнопкой «Возобновить». Подсказка так и говорила: «подождите и
возобновите прогрев вручную». Ждать надо было ровно паузу Telegram
(`tg_accounts.cooldown_until`) или снятия ограничения — оба факта у базы есть.

ЧТО ПРОВЕРЯЕМ на живом Postgres: `resume_auto_paused_plans` продолжает план
после FloodWait, когда пауза аккаунта истекла, и после ограничения, когда
прошли сутки и в риск-пульсе нет свежего ограничения. Не трогает: бан,
паузу человека, аккаунт с действующей паузой, свежее ограничение.
"""
from __future__ import annotations

import asyncio
import inspect
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 993517

_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


async def _clean(p):
    await p.execute("DELETE FROM account_warmup_plans WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM restriction_events WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM tg_accounts WHERE owner_id=$1", OWNER)


@pytest.fixture(scope="module")
def pool():
    if not DSN:
        pytest.skip("нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")
    import asyncpg

    async def _mk():
        return await asyncpg.create_pool(DSN, min_size=1, max_size=4)

    try:
        p = _run(_mk())
    except Exception as exc:
        pytest.skip(f"Postgres по INFRAGRAM_TEST_DSN недоступен: {str(exc)[:120]}")
    _run(_clean(p))
    yield p
    _run(_clean(p))
    _run(p.close())


_N = [0]


def _case(pool, *, reason: str, paused_h: float, cooldown_h: float | None = None,
          acc_status: str = "active", event_h: float | None = None) -> int:
    """Аккаунт + план на паузе. → id плана."""
    _N[0] += 1

    async def _go():
        acc = await pool.fetchval(
            "INSERT INTO tg_accounts(owner_id, phone, session_str, is_active, acc_status,"
            " cooldown_until) VALUES($1, $2, 's', TRUE, $3,"
            " CASE WHEN $4::float8 IS NULL THEN NULL"
            "      ELSE NOW() + make_interval(secs => $4::float8 * 3600) END)"
            " RETURNING id",
            OWNER, f"+7995{_N[0]:07d}", acc_status, cooldown_h)
        if event_h is not None:
            await pool.execute(
                "INSERT INTO restriction_events(owner_id, account_id, event_type, severity,"
                " created_at) VALUES($1, $2, 'peer_flood_restrict', 'warning',"
                " NOW() - make_interval(secs => $3::float8 * 3600))",
                OWNER, acc, event_h)
        return await pool.fetchval(
            "INSERT INTO account_warmup_plans(owner_id, account_id, current_day, target_days,"
            " daily_actions, status, pause_reason, pause_detail, paused_at)"
            " VALUES($1, $2, 3, 14, 5, 'paused', $3, 'деталь',"
            " NOW() - make_interval(secs => $4::float8 * 3600)) RETURNING id",
            OWNER, acc, reason, paused_h)
    return _run(_go())


def _status(pool, plan_id: int) -> str:
    return _run(pool.fetchval(
        "SELECT status FROM account_warmup_plans WHERE id=$1", plan_id))


def test_resume_rules(pool):
    from services import account_warmer as aw

    flood_done = _case(pool, reason="flood", paused_h=2, cooldown_h=-0.5)
    flood_waiting = _case(pool, reason="flood", paused_h=2, cooldown_h=3)
    flood_fresh = _case(pool, reason="flood", paused_h=0.1)
    restricted_clean = _case(pool, reason="restricted", paused_h=30, event_h=4 * 24)
    restricted_recent = _case(pool, reason="restricted", paused_h=30, event_h=10)
    restricted_young = _case(pool, reason="restricted", paused_h=5)
    still_spamblock = _case(pool, reason="restricted", paused_h=30, acc_status="spamblock")
    banned = _case(pool, reason="banned", paused_h=100)
    by_user = _case(pool, reason="user", paused_h=100)

    n = _run(aw.resume_auto_paused_plans(pool))

    assert _status(pool, flood_done) == "active", "пауза Telegram прошла — прогрев стоит"
    assert _status(pool, restricted_clean) == "active", "ограничение снято — прогрев стоит"
    for pid in (flood_waiting, flood_fresh, restricted_recent, restricted_young,
                still_spamblock, banned, by_user):
        assert _status(pool, pid) == "paused", f"план {pid} продолжен раньше времени"
    assert n == 2
    row = _run(pool.fetchrow(
        "SELECT pause_reason, paused_at FROM account_warmup_plans WHERE id=$1", flood_done))
    assert row["pause_reason"] is None and row["paused_at"] is None


def test_the_loop_resumes_before_it_reports():
    from services import account_warmer as aw

    src = inspect.getsource(aw.run_warmup_loop)
    assert src.index("resume_auto_paused_plans(pool)") < src.index("notify_paused_plans(pool, bot)")


def test_pause_hints_no_longer_ask_for_a_manual_resume():
    from services import warmup_status as ws

    for reason in ("flood", "restricted"):
        hint = ws.build_pause_alert("a", reason, 1, 14)
        assert "вручную" not in hint and "продолжится сам" in hint


def test_warm_all_takes_every_account_not_one_batch(pool, monkeypatch):
    """«Прогреть все» заводит планы всем подходящим, пакет за пакетом.

    Раньше за нажатие заводились 500 планов, и экран просил нажать ещё раз.
    """
    from services import account_warmer as aw
    from services import operation_bus

    async def _no_gates(*a, **k):
        return None
    monkeypatch.setattr(operation_bus, "enforce_gates", _no_gates)

    async def _go():
        await _clean(pool)
        for i in range(5):
            await pool.execute(
                "INSERT INTO tg_accounts(owner_id, phone, session_str, is_active, acc_status)"
                " VALUES($1, $2, 's', TRUE, 'active')", OWNER, f"+7996{i:07d}")
        res = await aw.create_warmup_plans_bulk(pool, OWNER, limit=2)
        n = await pool.fetchval(
            "SELECT count(*) FROM account_warmup_plans WHERE owner_id=$1 AND status='active'",
            OWNER)
        return res, n
    res, n = _run(_go())
    assert n == 5 and res["started"] == 5 and not res.get("left"), res
