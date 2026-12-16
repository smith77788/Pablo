"""Предохранитель темпа на живой базе: окна общие для процессов и переживают
деплой, политика владельца сохраняется, экран видит расход и паузы.

Окна лимитов живут в памяти двери (у неё нет пула). Если бы они не уходили в
базу, деплой обнулял бы их: аккаунт, сделавший за утро суточную норму
инвайтов, после выпуска получал бы её второй раз. Здесь «процесс» — чистая
память `pace_guard`, связь между процессами — только Postgres.

Нужен живой Postgres (INFRAGRAM_TEST_DSN); без него файл пропускается.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import os
import time

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

OWNER = 990_000_881

_LOOP = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
    asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


@pytest.fixture()
def pool():
    import asyncpg

    async def _make():
        return await asyncpg.create_pool(DSN, min_size=1, max_size=3)

    p = _run(_make())

    async def _clean():
        await p.execute("DELETE FROM account_pace_events WHERE account_id IN "
                        "(SELECT id FROM tg_accounts WHERE owner_id=$1)", OWNER)
        await p.execute("DELETE FROM tg_accounts WHERE owner_id=$1", OWNER)
        await p.execute("DELETE FROM account_pace_policy WHERE owner_id=$1", OWNER)

    try:
        _run(_clean())
        yield p
    finally:
        try:
            _run(_clean())
        finally:
            _run(p.close())


_PHONE_SEQ = 0


def _account(pool, **cols) -> int:
    global _PHONE_SEQ
    _PHONE_SEQ += 1
    # ms-%10^7: три аккаунта подряд в одну миллисекунду давали одинаковый phone
    # и UniqueViolation idx_tg_accounts_phone_owner.
    base = {"owner_id": OWNER,
            "phone": f"+7999{int(time.time() * 1000) % 10**7:07d}{_PHONE_SEQ:04d}",
            "session_str": "x", "is_active": True}
    base.update(cols)
    names = ", ".join(base)
    ph = ", ".join(f"${i+1}" for i in range(len(base)))
    return _run(pool.fetchval(
        f"INSERT INTO tg_accounts({names}) VALUES ({ph}) RETURNING id", *base.values()))


@pytest.fixture()
def pg(monkeypatch):
    from services import pace_guard

    pace_guard._reset_for_tests()
    monkeypatch.setattr(pace_guard, "_owner_of", lambda aid: OWNER)
    yield pace_guard
    pace_guard._reset_for_tests()


def test_windows_survive_a_restart_and_reach_the_other_process(pool, pg):
    acc = _account(pool)
    pg.set_policy(OWNER, "balanced", {"invite": {"min_interval_s": 0, "per_day": 3}})
    for _ in range(3):
        pg.note_sent(acc, ["invite"])
    # Процесс А пишет свои действия.
    assert _run(pg.flush_and_pull(pool, "proc-A")) == 3
    # Процесс Б (или А после деплоя) начинает с чистой памятью.
    pg._reset_for_tests()
    pg.set_policy(OWNER, "balanced", {"invite": {"min_interval_s": 0, "per_day": 3}})
    assert pg.check(acc, type("InviteToChannelRequest", (), {})())[0] == 0
    _run(pg.flush_and_pull(pool, "proc-B"))
    wait, why, _ = pg.check(acc, type("InviteToChannelRequest", (), {})())
    assert wait > 80000 and "суточный" in why
    # Свои строки второй раз не считаются.
    pg.note_sent(acc, ["join"])
    _run(pg.flush_and_pull(pool, "proc-B"))
    _run(pg.flush_and_pull(pool, "proc-B"))
    assert len(pg._WINDOWS[(acc, "join")]) == 1
    assert len(pg._WINDOWS[(acc, "invite")]) == 3


def test_write_failure_keeps_actions_for_next_round(pg):
    class Broken:
        async def execute(self, *a):
            raise RuntimeError("база моргнула")

    pg.note_sent(5, ["invite"])
    with pytest.raises(RuntimeError):
        _run(pg.flush_and_pull(Broken(), "proc-A"))
    assert len(pg._UNSAVED) == 1


def test_policy_save_and_reload(pool, pg):
    pol = _run(pg.save_policy(pool, OWNER, preset="careful"))
    assert pol["preset"] == "careful" and pol["overrides"] == {}
    pol = _run(pg.save_policy(pool, OWNER, overrides={
        "invite": {"per_hour": 7, "min_interval_s": pg.PRESETS["careful"]["invite"][0]}}))
    # Совпадающее с профилем значение — не правка.
    assert pol["overrides"] == {"invite": {"per_hour": 7}}
    assert pol["limits"]["invite"]["per_hour"] == 7
    pg._reset_for_tests()
    _run(pg.load_policies(pool))
    assert pg.limits_for_owner(OWNER)["invite"]["per_hour"] == 7
    # Смена профиля сбрасывает правки.
    pol = _run(pg.save_policy(pool, OWNER, preset="bold"))
    assert pol["overrides"] == {}
    with pytest.raises(ValueError):
        _run(pg.save_policy(pool, OWNER, preset="whatever"))


def test_screen_snapshot_shows_state_pause_and_usage(pool, pg):
    from services.mini_app_pace import snapshot

    now = dt.datetime.now(dt.timezone.utc)
    ok = _account(pool, first_name="Живой")
    paused = _account(pool, first_name="Пауза", cooldown_until=now + dt.timedelta(minutes=40),
                      status_reason="Предохранитель темпа: лимит в час")
    banned = _account(pool, first_name="Бан", acc_status="banned", is_active=False)
    _run(pg.save_policy(pool, OWNER, preset="balanced"))
    for _ in range(19):
        pg.note_sent(ok, ["invite"])
    _run(pg.flush_and_pull(pool, "proc-A"))
    snap = _run(snapshot(pool, OWNER))
    by = {a["id"]: a for a in snap["accounts"]}
    assert by[ok]["state"] == "ok"
    u = by[ok]["usage"][0]
    assert (u["kind"], u["hour"], u["day"], u["per_hour"], u["level"]) == ("invite", 19, 19, 20, "near")
    assert by[paused]["state"] == "pace" and 2300 < by[paused]["left_s"] <= 2400
    assert by[banned]["state"] == "lost"
    assert snap["counts"] == {"ok": 1, "pace": 1, "lost": 1}
    assert all(k["key"] != "report" for k in snap["kinds"])
