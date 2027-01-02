"""Напоминания в триале: следующий шаг из чеклиста, ровно два, только без результата."""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timedelta, timezone

import pytest

from services import trial_nudges

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 88_200_001
OTHER = 88_200_000   # id меньше OWNER: стоит раньше в ORDER BY owner_id


def test_next_step_is_the_checklists_own():
    cl = {"activated": False, "next_step": "persona",
          "steps": [{"id": "bot", "title": "Бот"}, {"id": "persona", "title": "Настроить ИИ-менеджера"}]}
    assert trial_nudges.next_step(cl)["title"] == "Настроить ИИ-менеджера"
    assert trial_nudges.next_step(dict(cl, activated=True)) is None
    assert trial_nudges.next_step(dict(cl, next_step=None)) is None


def test_texts_name_the_step_and_escape_it():
    step = {"title": "<b>шаг</b>", "hint": "сделайте так"}
    first = trial_nudges.nudge_text(1, step, 5)
    assert "осталось 5 дн." in first and "&lt;b&gt;шаг" in first and "сделайте так" in first
    assert "последнее" in trial_nudges.nudge_text(2, step, 2)


def test_days_left_rounds_up():
    now = datetime(2027, 1, 1, tzinfo=timezone.utc)
    assert trial_nudges.days_left(now + timedelta(hours=30), now) == 2
    assert trial_nudges.days_left(now + timedelta(minutes=5), now) == 1


_LOOP = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


async def _clean(p):
    for uid in (OWNER, OTHER):
        await _clean_one(p, uid)


async def _clean_one(p, uid):
    for t, col in (("subscription_trials", "owner_id"), ("subscriptions", "user_id"),
                   ("onboarding_progress", "owner_id"), ("onboarding_goals", "owner_id"),
                   ("notification_dedup", "user_id"), ("payments", "user_id")):
        await p.execute(f"DELETE FROM {t} WHERE {col} = $1", uid)


@pytest.fixture()
def pool(monkeypatch):
    if not DSN:
        pytest.skip("нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")
    monkeypatch.setenv("ADMIN_IDS", "")
    import asyncpg
    try:
        p = _run(asyncpg.create_pool(DSN, min_size=1, max_size=4))
    except Exception as exc:
        pytest.skip(f"Postgres по INFRAGRAM_TEST_DSN недоступен: {str(exc)[:120]}")
    _run(_clean(p))
    yield p
    _run(_clean(p))
    _run(p.close())


def _trial(pool, days_ago: float):
    _run(pool.execute(
        "INSERT INTO subscription_trials(owner_id, granted_at, expires_at, days, account_tg_user_ids) "
        "VALUES ($1, now() - make_interval(secs => $2), now() - make_interval(secs => $2) "
        "+ interval '7 days', 7, '{}')", OWNER, days_ago * 86400))
    _run(pool.execute(
        "INSERT INTO subscriptions(user_id, plan, expires_at, is_active) "
        "SELECT owner_id, 'paid', expires_at, true FROM subscription_trials WHERE owner_id=$1",
        OWNER))


def _sent(pool, monkeypatch):
    from database import db
    out = []

    async def fake(pool_, bot, uid, pref, text, reply_markup=None, **kw):
        out.append((uid, pref, text))
        return True
    monkeypatch.setattr(db, "notify_if_enabled", fake)
    monkeypatch.setattr(trial_nudges, "_markup", lambda: None)
    return out


def test_two_nudges_then_silence(pool, monkeypatch):
    out = _sent(pool, monkeypatch)
    _trial(pool, 1)
    assert _run(trial_nudges.check_once(pool, None)) == 0          # первый день — рано
    _run(_clean(pool))
    _trial(pool, 2.5)
    assert _run(trial_nudges.check_once(pool, None)) == 1
    assert _run(trial_nudges.check_once(pool, None)) == 0          # второй раз то же — нет
    assert out[0][0] == OWNER and out[0][1] == "advice" and "Пробный период" in out[0][2]
    _run(pool.execute("UPDATE subscription_trials SET granted_at = granted_at - interval '3 days' "
                      "WHERE owner_id=$1", OWNER))
    assert _run(trial_nudges.check_once(pool, None)) == 1          # пятый день — второе
    assert "последнее" in out[-1][2]
    assert _run(trial_nudges.check_once(pool, None)) == 0


def test_no_nudge_after_result_or_payment(pool, monkeypatch):
    _sent(pool, monkeypatch)
    _trial(pool, 3)
    _run(pool.execute("INSERT INTO onboarding_progress(owner_id, activated_at) VALUES ($1, now())",
                      OWNER))
    assert _run(trial_nudges.check_once(pool, None)) == 0
    _run(pool.execute("DELETE FROM onboarding_progress WHERE owner_id=$1", OWNER))
    _run(pool.execute("UPDATE subscriptions SET expires_at = expires_at + interval '30 days' "
                      "WHERE user_id=$1", OWNER))                  # оплатил поверх триала
    assert _run(trial_nudges.check_once(pool, None)) == 0


def test_nudges_are_started_with_the_bot():
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / "main.py").read_text("utf-8")
    assert "trial_nudges.run, pool, bot" in src


def test_already_nudged_owners_do_not_starve_the_rest(pool, monkeypatch):
    """Прод-разбор 02.01.2027: уже получившие напоминание отсекались в питоне
    ПОСЛЕ LIMIT, и первые BATCH владельцев занимали выборку навсегда."""
    out = _sent(pool, monkeypatch)
    for uid in (OTHER, OWNER):
        _run(pool.execute(
            "INSERT INTO subscription_trials(owner_id, granted_at, expires_at, days, "
            "account_tg_user_ids) VALUES ($1, now() - interval '3 days', "
            "now() + interval '4 days', 7, '{}')", uid))
    _run(pool.execute(
        "INSERT INTO notification_dedup(user_id, dedup_key, last_sent) "
        "SELECT owner_id, 'trial_nudge:' || to_char(granted_at AT TIME ZONE 'UTC', "
        "'YYYY-MM-DD') || ':1', now() FROM subscription_trials WHERE owner_id=$1", OTHER))
    monkeypatch.setattr(trial_nudges, "BATCH", 1)
    assert _run(trial_nudges.check_once(pool, None)) == 1
    assert out[-1][0] == OWNER


def test_nudges_wait_for_daytime_in_kyiv():
    from datetime import datetime, timezone
    # 00:30 UTC зимой — 02:30 по Киеву: ночь, не пишем.
    assert not trial_nudges.in_send_window(datetime(2027, 1, 2, 0, 30, tzinfo=timezone.utc))
    assert trial_nudges.in_send_window(datetime(2027, 1, 2, 9, 0, tzinfo=timezone.utc))
    assert not trial_nudges.in_send_window(datetime(2027, 1, 2, 18, 30, tzinfo=timezone.utc))
