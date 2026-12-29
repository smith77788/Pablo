"""Проверка ресурсов ловит ВСЕ ограничения Telegram и проходит все каналы.

Запрос владельца (03.12.2026): «проверка ресурсов должна учитывать всё, и
расширить 200 каналов за проход до максимума, чтобы проверялись все каналы».

Что было не так:
* сверка (`drift_detector`) брала за круг не больше 200 строк по всей базе и
  40 каналов на аккаунт, аккаунты шли по одному — у владельца с сотнями
  каналов полный обход растягивался на сутки;
* ограничение канала только на части платформ (например, iOS) сверка
  распознавала и молча выбрасывала;
* скрытие из поиска и блокировку бота с живым токеном видела только ручная
  проверка — по расписанию их не смотрел никто.
"""
from __future__ import annotations

import inspect
import os
from datetime import datetime, timezone

import pytest

from database import db
from services import tg_block

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _flat(q: str) -> str:
    return " ".join(str(q).split())


# ── Сверка проходит все каналы ───────────────────────────────────────────────

def test_round_has_no_global_cap_and_reads_big_batches():
    from services import drift_detector as dd
    src = _flat(inspect.getsource(dd._check_all))
    assert "LIMIT 200" not in src, "круг снова ограничен 200 каналами на всю базу"
    assert dd._BATCH_SIZE >= 200
    assert dd._PARALLEL_ACCOUNTS > 1
    assert "asyncio.gather(" in src


class _Pool:
    def __init__(self, channels, accounts):
        self.channels = channels
        self.accounts = accounts
        self.executed: list[tuple[str, tuple]] = []

    async def fetch(self, q, *a):
        return self.channels if "FROM managed_channels mc" in q else []

    async def fetchrow(self, q, *a):
        if "FROM tg_accounts" in q and "WHERE id=$1" in q:
            acc = self.accounts.get(a[0])
            return acc if acc and acc["owner_id"] == a[1] else None
        return None

    async def fetchval(self, q, *a):
        self.executed.append((_flat(q), a))
        return None

    async def execute(self, q, *a):
        self.executed.append((_flat(q), a))
        return "UPDATE 1"


def _ch(cid, acc_id):
    return {"id": cid, "owner_id": 10, "acc_id": acc_id, "channel_id": 1000 + cid,
            "title": f"Канал {cid}", "username": "", "about": "",
            "access_hash": 555, "tg_blocked_at": None}


@pytest.fixture
def _drift(monkeypatch):
    from services import account_manager, op_worker, tg_block_watch

    seen: dict = {"batches": [], "infos": {}}

    async def _fake_info(session_str, ids, **kw):
        seen["batches"].append((session_str, list(ids), kw.get("limit")))
        return {int(i): seen["infos"].get(int(i)) or {
            "title": f"Канал {int(i) - 1000}", "username": "", "about": "",
            "members_count": 1, "restricted": False, "restriction_reasons": []}
            for i in ids}

    async def _true(*a, **k):
        return True

    async def _none(*a, **k):
        return None

    async def _notify(*a, **k):
        return True

    monkeypatch.setattr(account_manager, "get_channels_full_info", _fake_info)
    monkeypatch.setattr(op_worker, "try_claim_account", _true)
    monkeypatch.setattr(op_worker, "release_accounts", _none)
    monkeypatch.setattr(db, "notify_if_enabled", _notify)
    monkeypatch.setattr(tg_block_watch, "check_wave", _none)
    return seen


@pytest.mark.asyncio
async def test_every_account_reads_all_its_channels_in_one_round(_drift):
    from services import drift_detector as dd

    accs = {a: {"id": a, "owner_id": 10, "session_str": f"s{a}", "is_active": True}
            for a in (7, 8)}
    chans = [_ch(i, 7) for i in range(1, 151)] + [_ch(i, 8) for i in range(151, 301)]
    pool = _Pool(chans, accs)
    backlog = await dd._check_all(pool, bot=None)
    got = {s: len(ids) for s, ids, _ in _drift["batches"]}
    assert got == {"s7": 150, "s8": 150}, f"не все каналы прочитаны за круг: {got}"
    assert backlog is False


@pytest.mark.asyncio
async def test_platform_only_restriction_is_recorded(_drift):
    from services import drift_detector as dd

    _drift["infos"][1001] = {"title": "Канал 1", "username": "", "about": "",
                             "members_count": 1, "restricted": True,
                             "restriction_reasons": [{"platform": "ios", "reason": "porn"}]}
    pool = _Pool([_ch(1, 7), _ch(2, 7)], {7: {"id": 7, "owner_id": 10,
                                               "session_str": "s7", "is_active": True}})
    await dd._check_all(pool, bot=None)
    sets = [a for q, a in pool.executed if "SET tg_partial_reason=v.reason" in q]
    assert sets and sets[0][1] == [1001] and "iOS" in sets[0][2][0], (
        "ограничение на части платформ снова выброшено молча")
    clears = [a for q, a in pool.executed if "SET tg_partial_reason=NULL" in q]
    assert clears and clears[0][1] == [1002]
    assert not any("SET tg_blocked_at=now()" in q for q, _ in pool.executed), (
        "частичное ограничение — не блокировка: канал остаётся в работе")


# ── Метки для экрана ─────────────────────────────────────────────────────────

def test_limits_labels():
    at = datetime.now(timezone.utc)
    got = tg_block.describe_limits({"tg_partial_reason": "порнографический контент — только iOS",
                                    "tg_search_hidden_at": at})
    assert [x["label"] for x in got] == ["⚠️ Ограничен на части устройств",
                                         "🕶 Скрыт из поиска Telegram"]
    assert tg_block.describe_limits({}) == []


def test_blocked_bot_has_its_own_state():
    from services import bot_health
    d = bot_health.describe({"is_active": True, "fail_streak": 0,
                             "tg_blocked_at": datetime.now(timezone.utc),
                             "tg_block_reason": "нарушение правил Telegram"})
    assert d["state"] == "tg_blocked" and d["attention"] is True
    assert "нарушение правил Telegram" in d["hint"]


def test_screens_show_limits_and_bot_block():
    from services import mini_app_bots, mini_app_channels
    assert "describe_limits(" in inspect.getsource(mini_app_channels)
    assert "mb.tg_blocked_at" in inspect.getsource(mini_app_bots)
    html = open(os.path.join(_ROOT, "mini_app", "index.html"), encoding="utf-8").read()
    # The catalogue and its details now belong to the same domain module.
    assert 'src="screens/app_channels.js"' in html
    with open(os.path.join(_ROOT, "mini_app", "screens", "app_channels.js"), encoding="utf-8") as f:
        channels = f.read()
    assert "c.tg_limits" in channels.split("function buildChDetail(", 1)[1].split("\nfunction ", 1)[0]
    assert "c.tg_limits" in channels.split("function renderChannels(", 1)[1].split("\nfunction ", 1)[0]


# ── Проверка ограничений по расписанию ───────────────────────────────────────

@pytest.mark.asyncio
async def test_scheduled_check_respects_plan_and_spends_nothing(monkeypatch):
    from bot.utils import subscription
    from services import operation_bus, tg_block_watch as w

    submitted: list = []

    class _P:
        async def fetch(self, q, *a):
            assert "check_owned_restrictions" in q
            return [{"owner_id": 1}, {"owner_id": 2}]

        async def fetchval(self, q, *a):
            return 5

    async def _plan(pool, uid, min_plan):
        return uid == 1

    async def _submit(pool, uid, op_type, params, **kw):
        submitted.append((uid, op_type, params))
        return 99

    monkeypatch.setattr(subscription, "require_plan", _plan)
    monkeypatch.setattr(operation_bus, "submit", _submit)
    assert await w.schedule_due_checks(_P()) == 1
    assert submitted == [(1, "check_owned_restrictions",
                          {"owner_id": 1, "scheduled": True})], (
        "владельцу без тарифа фоновая проверка потратила бы пробный период или квоту")


def test_scheduled_check_runs_in_background_and_stays_quiet():
    main_src = open(os.path.join(_ROOT, "main.py"), encoding="utf-8").read()
    assert '_resilient("tg_block_checks", _tg_block_watch.run_scheduled_checks' in main_src
    from services import op_worker
    src = inspect.getsource(op_worker)
    assert "await _scheduled_report_wanted(pool, owner_id, op_type, params, result," in src
    # Плановая проверка молчит, если нового нет и она не упала.
    import asyncio
    assert asyncio.run(op_worker._scheduled_report_wanted(
        None, 1, "check_owned_restrictions", {"scheduled": True},
        {"notify_owner": False}, "done", "")) is False
    assert asyncio.run(op_worker._scheduled_report_wanted(
        None, 1, "check_owned_restrictions", {"scheduled": True},
        {"notify_owner": True}, "done", "")) is True
    exec_src = inspect.getsource(op_worker._exec_check_owned_restrictions)
    assert '"notify_owner": bool(_new_blocked or _new_hidden)' in exec_src
    assert "mark_bot_blocked(" in exec_src and "set_search_hidden(" in exec_src
    assert "check_wave(" in exec_src


def test_schema_v429():
    sql = open(os.path.join(_ROOT, "schema_v429_tg_restrictions_full.sql"),
               encoding="utf-8").read()
    for col in ("tg_partial_reason", "tg_search_hidden_at", "tg_blocked_at", "tg_block_reason"):
        assert f"ADD COLUMN IF NOT EXISTS {col}" in sql
