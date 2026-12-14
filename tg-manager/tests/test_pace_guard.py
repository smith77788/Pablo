"""Предохранитель темпа: лимиты на аккаунт соблюдаются на двери к Telegram,
а его собственная пауза не засчитывается аккаунту как флуд.

Опрос владельца 01.12.2026: «частые баны при операциях», «нет защиты от
слишком частых действий». До предохранителя упреждающий лимит был один —
суточный бюджет на всю платформу, без счёта в час и без интервала, и инвайты
с ЛС он не считал вовсе: путь, который сам не держал паузы, шёл так быстро,
как отвечал Telegram.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import time

import pytest

from services import pace_guard as pg


def _req(name, **attrs):
    return type(name, (), attrs)()


def _peer(cls, user_id=None):
    p = type(cls, (), {})()
    p.user_id = user_id
    return p


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    pg._reset_for_tests()
    monkeypatch.setattr(pg, "_owner_of", lambda aid: 1)
    pg.set_policy(1, "balanced")
    yield
    pg._reset_for_tests()


# ── Виды действий ───────────────────────────────────────────────────────────

def test_request_kinds():
    assert pg.kinds_of(_req("InviteToChannelRequest")) == ["invite"]
    assert pg.kinds_of(_req("ImportChatInviteRequest")) == ["join"]
    assert pg.kinds_of(_req("SendMessageRequest", peer=_peer("InputPeerUser", 5))) == ["dm"]
    assert pg.kinds_of(_req("SendMessageRequest", peer=_peer("InputPeerChannel"))) == ["post"]
    # «Избранное» и служебные боты — не действия наружу.
    assert pg.kinds_of(_req("SendMessageRequest", peer=_peer("InputPeerSelf"))) == []
    assert pg.kinds_of(_req("SendMessageRequest", peer=_peer("InputPeerUser", 93372553))) == []
    # Чтение не считается.
    assert pg.kinds_of(_req("GetHistoryRequest")) == []


def test_reports_are_not_touched():
    """Жалобы и Strike этот модуль не трогает (решение владельца 07.12.2026)."""
    for name in ("ReportRequest", "ReportPeerRequest", "ReportSpamRequest"):
        assert pg.kinds_of(_req(name)) == []
    assert "report" not in pg.KINDS
    for preset in pg.PRESETS.values():
        assert "report" not in preset


# ── Три лимита ──────────────────────────────────────────────────────────────

def test_min_interval_between_actions():
    t0 = 1_000_000.0
    req = _req("InviteToChannelRequest")
    wait, _, kinds = pg.check(7, req, now=t0)
    assert wait == 0 and kinds == ["invite"]
    pg.note_sent(7, kinds, now=t0)
    wait, why, _ = pg.check(7, req, now=t0 + 5)
    assert wait == pytest.approx(15, abs=0.01)   # «Обычный»: инвайт раз в 20 с
    assert "интервал" in why
    assert pg.check(7, req, now=t0 + 20.01)[0] == 0
    # Другой аккаунт и другой вид не затронуты.
    assert pg.check(8, req, now=t0 + 5)[0] == 0
    assert pg.check(7, _req("JoinChannelRequest"), now=t0 + 5)[0] == 0


def test_hourly_cap_holds_until_the_oldest_action_leaves_the_hour():
    pg.set_policy(1, "balanced", {"invite": {"min_interval_s": 0, "per_hour": 3}})
    t0 = 2_000_000.0
    req = _req("InviteToChannelRequest")
    for i in range(3):
        assert pg.check(7, req, now=t0 + i)[0] == 0
        pg.note_sent(7, ["invite"], now=t0 + i)
    wait, why, _ = pg.check(7, req, now=t0 + 10)
    assert wait == pytest.approx(3600 - 10, abs=0.01)
    assert "в час" in why
    assert pg.check(7, req, now=t0 + 3600.5)[0] == 0


def test_daily_cap():
    pg.set_policy(1, "balanced", {"join": {"min_interval_s": 0, "per_hour": 0, "per_day": 2}})
    t0 = 3_000_000.0
    pg.note_sent(7, ["join"], now=t0)
    pg.note_sent(7, ["join"], now=t0 + 4000)
    wait, why, _ = pg.check(7, _req("JoinChannelRequest"), now=t0 + 5000)
    assert wait == pytest.approx(86400 - 5000, abs=0.01)
    assert "суточный" in why


def test_batch_must_fit_whole():
    pg.set_policy(1, "balanced", {"invite": {"min_interval_s": 0, "per_hour": 3}})
    t0 = 4_000_000.0
    pg.note_sent(7, ["invite", "invite"], now=t0)
    wait, why, kinds = pg.check(7, [_req("InviteToChannelRequest")] * 2, now=t0 + 1)
    assert wait > 0 and "пачка" in why and kinds == ["invite", "invite"]


def test_off_preset_has_no_limits():
    pg.set_policy(1, "off")
    for _ in range(100):
        pg.note_sent(7, ["invite"])
    assert pg.check(7, _req("InviteToChannelRequest"))[0] == 0


def test_direct_path_limits_only_mass_kinds():
    """Мимо операций: инвайт держим, личную переписку человека — нет."""
    t0 = 5_000_000.0
    pg.note_sent(7, ["dm"], now=t0)
    pg.note_sent(7, ["invite"], now=t0)
    dm = _req("SendMessageRequest", peer=_peer("InputPeerUser", 5))
    assert pg.check(7, dm, in_operation=False, now=t0 + 1)[0] == 0
    assert pg.check(7, dm, in_operation=True, now=t0 + 1)[0] > 0
    assert pg.check(7, _req("InviteToChannelRequest"), in_operation=False, now=t0 + 1)[0] > 0


def test_overrides_are_clamped_and_unknown_kinds_dropped():
    ov = pg.normalize_overrides('{"invite": {"per_hour": -5, "per_day": "999999"},'
                                ' "report": {"per_hour": 1}, "dm": "x"}')
    assert ov == {"invite": {"per_hour": 0, "per_day": 50000}}
    lim = pg.resolve_limits("careful", ov)
    assert lim["invite"]["per_hour"] == 0
    assert lim["invite"]["min_interval_s"] == pg.PRESETS["careful"]["invite"][0]
    assert pg.resolve_limits("nonsense")["dm"]["per_day"] == pg.PRESETS["balanced"]["dm"][2]


# ── Дверь ───────────────────────────────────────────────────────────────────

def test_guard_refuses_with_flood_wait_and_marks_it_ours():
    pg.set_policy(1, "balanced", {"invite": {"min_interval_s": 0, "per_hour": 1}})
    req = _req("InviteToChannelRequest")
    kinds = asyncio.run(pg.guard(7, req, in_operation=True))
    pg.note_sent(7, kinds)
    with pytest.raises(Exception) as ei:
        asyncio.run(pg.guard(7, req, in_operation=True))
    err = ei.value
    assert type(err).__name__ == "FloodWaitError"
    assert 3500 < err.seconds <= 3601
    assert getattr(err, "infragram_pace_guard", False)
    assert pg.self_imposed(7) and "в час" in pg.self_imposed(7)


def test_guard_waits_short_interval_inline(monkeypatch):
    slept = []

    async def fake_sleep(s):
        slept.append(s)

    monkeypatch.setattr(pg.asyncio, "sleep", fake_sleep)
    pg.set_policy(1, "balanced", {"reaction": {"min_interval_s": 10}})
    pg.note_sent(7, ["reaction"])
    kinds = asyncio.run(pg.guard(7, _req("SendReactionRequest"), in_operation=True))
    assert kinds == ["reaction"] and slept and 9 < slept[0] <= 10


class _FakeClient:
    def __init__(self, raise_exc=None):
        self.sent = []
        self.raise_exc = raise_exc

    async def _call(self, sender, request, *a, **k):
        self.sent.append(type(request).__name__)
        if self.raise_exc:
            raise self.raise_exc
        return "ok"


def test_door_stops_over_limit_request_before_telegram(monkeypatch):
    """Регресс: сверх лимита запрос не должен уходить к Telegram — без
    предохранителя на двери fake-клиент получил бы все пять инвайтов."""
    from services import account_gate, account_manager

    monkeypatch.setattr(account_gate, "in_operation", lambda: True)
    pg.set_policy(1, "balanced", {"invite": {"min_interval_s": 0, "per_hour": 2}})
    client = _FakeClient()
    account_manager._wrap_client_flood_floor(client, 4242)
    refused = 0
    for _ in range(5):
        try:
            asyncio.run(client._call(None, _req("InviteToChannelRequest")))
        except Exception as e:
            assert type(e).__name__ == "FloodWaitError"
            refused += 1
    assert client.sent == ["InviteToChannelRequest"] * 2
    assert refused == 3


def test_real_flood_wait_clears_the_our_pause_mark(monkeypatch):
    from services import account_gate, account_manager

    monkeypatch.setattr(account_gate, "in_operation", lambda: True)
    pg.mark_self_imposed(4343, 100, "лимит в час")
    real = type("FloodWaitError", (Exception,), {})("A wait of 60 seconds is required")
    real.seconds = 60
    client = _FakeClient(raise_exc=real)
    account_manager._wrap_client_flood_floor(client, 4343)
    with pytest.raises(Exception):
        asyncio.run(client._call(None, _req("GetHistoryRequest")))
    assert pg.self_imposed(4343) is None


# ── Пауза предохранителя ≠ флуд Telegram ───────────────────────────────────

class _Pool:
    def __init__(self):
        self.calls = []

    async def execute(self, sql, *args):
        self.calls.append((sql, args))
        return "UPDATE 1"


def test_own_pause_is_not_counted_as_flood():
    from services import flood_engine as fe

    aid = 919191
    st = fe.get_account_state(aid)
    st.consecutive_floods, st.risk_score = 0, 0.0
    pg.mark_self_imposed(aid, 1800, "лимит в час: инвайты — 20 в час")
    pool = _Pool()
    applied = asyncio.run(fe.record_flood(pool, aid, 1800, "invite"))
    assert applied == 1800
    assert st.consecutive_floods == 0 and st.risk_score == 0.0
    assert st.cooldown_until > time.monotonic() + 1700
    sql, args = pool.calls[0]
    assert "UPDATE tg_accounts" in sql
    # (секунды, id, bump, set_status, reason, flood, owner)
    assert args[2] == 0 and args[5] is False
    assert args[4].startswith("Предохранитель темпа")
    # Никакой строки в журнал флудов.
    assert not any("account_flood_log" in c[0] for c in pool.calls)


def test_direct_cooldown_with_flood_bump_respects_our_mark():
    """dm_engine/op_worker пишут паузу сами с bump_flood_count=True."""
    from services import flood_engine as fe

    pg.mark_self_imposed(929292, 600, "интервал")
    pool = _Pool()
    assert asyncio.run(fe.apply_cooldown(pool, 929292, 600, reason="dm flood_wait",
                                         bump_flood_count=True))
    args = pool.calls[0][1]
    assert args[2] == 0 and args[5] is False


def test_real_flood_still_counts():
    from services import flood_engine as fe

    aid = 939393
    st = fe.get_account_state(aid)
    st.consecutive_floods = 0
    pool = _Pool()
    asyncio.run(fe.record_flood(pool, aid, 120, "invite"))
    assert st.consecutive_floods == 1
    args = pool.calls[0][1]
    assert args[2] == 1 and args[5] is True


# ── Состояние аккаунта на экране ───────────────────────────────────────────

def test_account_state_labels():
    from services.mini_app_pace import classify

    now = dt.datetime(2026, 12, 7, 12, tzinfo=dt.timezone.utc)
    later = now + dt.timedelta(minutes=30)
    base = {"is_active": True, "acc_status": "active", "status_reason": ""}
    assert classify(base, now)["state"] == "ok"
    assert classify({**base, "acc_status": "banned"}, now)["state"] == "lost"
    assert classify({**base, "acc_status": "spamblock"}, now)["state"] == "restricted"
    assert classify({**base, "acc_status": "session_expired"}, now)["state"] == "session"
    fl = classify({**base, "cooldown_until": later,
                   "status_reason": "invite cooldown after FloodWait (60s)"}, now)
    assert fl["state"] == "flood" and fl["until"] == later
    own = classify({**base, "cooldown_until": later,
                    "status_reason": "Предохранитель темпа: лимит в час"}, now)
    assert own["state"] == "pace"
    assert classify({**base, "in_operation": True}, now)["state"] == "busy"
    # Истёкшая аренда — уже не занят.
    assert classify({**base, "in_operation": True,
                     "op_lease_until": now - dt.timedelta(minutes=1)}, now)["state"] == "ok"
    # Пауза на потерянном аккаунте — всё равно потерянный.
    assert classify({**base, "acc_status": "banned", "cooldown_until": later}, now)["state"] == "lost"
