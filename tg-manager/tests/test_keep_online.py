"""«Держать в сети» (services/keep_online): режимы, держатель, уступка сессии.

Регресс жалобы владельца 25.12.2026: «Infragram не умеет держать аккаунты
флота онлайн». Аккаунт был «в сети» только пока на нём шла операция, потом
подключение закрывалось, а Telegram гасил статус через пять минут. Теперь
держатель отмечает аккаунт «в сети» чаще, чем Telegram его гасит, сам
переподключается после обрыва, уходит в паузу на FloodWait и карантине и
уступает сессию проверке здоровья.
"""
from __future__ import annotations

import asyncio
import random
from datetime import datetime, timezone

import pytest

from services import keep_online as ko
from services import shared_sessions

TELEGRAM_OFFLINE_AFTER_S = 300.0


# ── Режимы ───────────────────────────────────────────────────────────────────

def test_modes_are_checked_and_ordered():
    assert ko.normalize_modes(["mixed", "day", "day"]) == ["day", "mixed"]
    assert ko.normalize_modes([]) == []
    assert ko.normalize_modes(None) == []
    assert ko.normalize_modes(["day", "night"]) is None
    assert ko.normalize_modes("day evening") == ["day", "evening"]
    assert ko.normalize_modes({"x": 1}) is None
    assert ko.modes_label([]) == "выключено"
    assert ko.modes_label(["evening", "day"]) == "днём (9–18), вечером (18–24)"


def test_windows_follow_local_time_with_own_shift():
    acc = 7
    shift = ko.edge_shift_min(acc)
    assert -ko.EDGE_JITTER_MIN <= shift <= ko.EDGE_JITTER_MIN
    assert ko.edge_shift_min(acc) == shift, "сдвиг аккаунта обязан быть стабильным"
    noon, three_am, nine_pm = 12 * 60, 3 * 60, 21 * 60
    assert ko.in_window(["day"], noon, acc)
    assert not ko.in_window(["day"], nine_pm, acc)
    assert ko.in_window(["evening"], nine_pm, acc)
    assert not ko.in_window(["evening"], noon, acc)
    assert not ko.in_window(["day", "evening"], three_am, acc)
    assert ko.in_window(["always"], three_am, acc)
    assert not ko.in_window(["mixed"], noon, acc), "смешанный — заходами, а не окном"


def test_fleet_edges_are_not_in_one_minute():
    shifts = {ko.edge_shift_min(i) for i in range(1, 200)}
    assert len(shifts) > 20, "весь флот выходит в сеть в одну минуту — подпись фермы"


def test_mixed_bursts_last_from_seconds_to_tens_of_minutes():
    rng = random.Random(1)
    bursts = [ko.mixed_burst_seconds(rng) for _ in range(2000)]
    assert min(bursts) >= ko.MIXED_BURST_MIN_S and max(bursts) <= ko.MIXED_BURST_MAX_S
    assert any(b < 30 for b in bursts), "нет коротких заходов на несколько секунд"
    assert any(b > 20 * 60 for b in bursts), "нет долгих заходов на десятки минут"
    gaps = [ko.mixed_gap_seconds(rng) for _ in range(200)]
    assert min(gaps) >= ko.MIXED_GAP_MIN_S and max(gaps) <= ko.MIXED_GAP_MAX_S


def test_ping_comes_before_telegram_drops_the_status():
    rng = random.Random(2)
    assert max(ko.ping_interval(rng) for _ in range(500)) < TELEGRAM_OFFLINE_AFTER_S


def test_describe_for_card():
    d = ko.describe({"keep_online_modes": ["mixed", "day"], "keep_online_state": "online",
                     "keep_online_note": None, "keep_online_seen_at": None})
    assert d["modes"] == ["day", "mixed"] and d["enabled"]
    assert d["state_title"] == "🟢 В сети"
    assert [c["key"] for c in d["choices"]] == ["always", "day", "evening", "mixed"]
    off = ko.describe({"keep_online_modes": [], "keep_online_state": "online",
                       "keep_online_note": "старое"})
    assert off["state"] == "off" and off["state_title"] == "Выключено" and not off["note"]


# ── Держатель ────────────────────────────────────────────────────────────────

class _Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class _Client:
    def __init__(self):
        self.statuses: list[bool] = []
        self.connected = True
        self.disconnects = 0
        self.fail_with: BaseException | None = None

    async def status(self, offline: bool):
        if self.fail_with is not None:
            raise self.fail_with
        self.statuses.append(bool(offline))
        return True

    def is_connected(self):
        return self.connected

    async def disconnect(self):
        self.disconnects += 1
        self.connected = False


class _Pool:
    def __init__(self, rows):
        self.rows = rows
        self.writes: list[tuple] = []

    async def fetch(self, q, *a):
        return [dict(r) for r in self.rows]

    async def execute(self, q, *a):
        self.writes.append((q, a))
        return "UPDATE 1"


def _row(**kw):
    base = {"id": 11, "owner_id": 5, "session_str": "sess", "is_active": True,
            "acc_status": "active", "cooldown_until": None, "keep_online_modes": ["always"],
            "keep_online_state": None, "geo_country": None, "username": "acc11",
            "first_name": None, "phone": None, "proxy_url": None}
    base.update(kw)
    return base


def _keeper(monkeypatch, rows, *, minute=12 * 60, quarantined=False):
    pool = _Pool(rows)
    clock = _Clock()
    keeper = ko.Keeper(pool, None, clock=clock, rng=random.Random(3))
    clients: list[_Client] = []

    async def connect(a, row):
        c = _Client()
        clients.append(c)
        a.client = c
        return True

    async def local_minute(row, now_utc):
        return minute

    async def quarantine(acc_id):
        return quarantined

    async def status(a, offline):
        await a.client.status(offline)

    monkeypatch.setattr(keeper, "_status", status)
    monkeypatch.setattr(keeper, "_connect", connect)
    monkeypatch.setattr(keeper, "_local_minute", local_minute)
    monkeypatch.setattr(keeper, "_quarantined", quarantine)
    monkeypatch.setattr(shared_sessions, "enabled", lambda owner=None: True)
    return keeper, clock, clients, pool


def _run(coro):
    return asyncio.run(coro)


def test_account_stays_online_longer_than_telegram_keeps_the_status(monkeypatch):
    keeper, clock, clients, pool = _keeper(monkeypatch, [_row()])

    async def go():
        marks = []
        for _ in range(int(3600 / ko.TICK_S)):  # час
            before = len(clients[-1].statuses) if clients else 0
            await keeper.tick()
            if len(clients[-1].statuses) > before:
                marks.append(clock.t)
            assert keeper.accs[11].online
            clock.t += ko.TICK_S
        gaps = [b - a for a, b in zip(marks, marks[1:])]
        # Отметка «в сети» приходит раньше, чем Telegram гасит статус.
        assert gaps and max(gaps) < TELEGRAM_OFFLINE_AFTER_S, gaps
        return keeper.accs[11]

    a = _run(go())
    pings = sum(1 for c in clients for s in c.statuses if s is False)
    assert pings >= 3600 / ko.PING_MAX_S - 1, pings
    assert len(clients) == 1, "живое подключение не должно переоткрываться"
    assert a.state == "online"
    assert any("keep_online_state" in q and a_[1] == "online" for q, a_ in pool.writes)


def test_dropped_connection_is_taken_again(monkeypatch):
    keeper, clock, clients, _ = _keeper(monkeypatch, [_row()])

    async def go():
        await keeper.tick()
        clients[0].connected = False  # сеть оборвалась
        clock.t += 20
        await keeper.tick()

    _run(go())
    assert len(clients) == 2, "после обрыва держатель обязан переподключиться сам"
    assert clients[1].statuses == [False]
    assert keeper.accs[11].state == "online"


def test_flood_wait_pauses_and_is_written_to_the_pulse(monkeypatch):
    from telethon.errors import FloodWaitError
    keeper, clock, clients, _ = _keeper(monkeypatch, [_row()])
    noted = []

    async def note_flood(pool, acc_id, exc, action):
        noted.append((acc_id, action))
        return 600

    import services.flood_engine as fe
    monkeypatch.setattr(fe, "note_flood", note_flood)

    async def go():
        await keeper.tick()
        flood = FloodWaitError("пауза")
        flood.seconds = 600
        clients[0].fail_with = flood
        clock.t += ko.PING_MAX_S + 1
        await keeper.tick()
        clock.t += 120
        await keeper.tick()

    _run(go())
    a = keeper.accs[11]
    assert noted == [(11, "keep_online")]
    assert a.state == "paused" and a.client is None
    assert len(clients) == 1, "во время флуд-паузы переподключаться нельзя"


@pytest.mark.parametrize("row,quarantined,why", [
    (_row(is_active=False), False, "выключен"),
    (_row(acc_status="banned"), False, "недоступен"),
    (_row(cooldown_until=datetime(2999, 1, 1, tzinfo=timezone.utc)), False, "флуд"),
    (_row(), True, "карантин"),
])
def test_risky_account_is_not_kept_online(monkeypatch, row, quarantined, why):
    keeper, clock, clients, _ = _keeper(monkeypatch, [row], quarantined=quarantined)
    _run(keeper.tick())
    a = keeper.accs[11]
    assert clients == [] and a.state == "paused" and why in a.note


def test_over_the_owner_cap_waits(monkeypatch):
    monkeypatch.setenv("KEEP_ONLINE_MAX_PER_OWNER", "1")
    keeper, clock, clients, _ = _keeper(monkeypatch, [_row(id=1), _row(id=2)])
    _run(keeper.tick())
    assert keeper.accs[1].state == "online"
    assert keeper.accs[2].state == "paused" and "очереди" in keeper.accs[2].note


def test_new_connections_are_spaced(monkeypatch):
    keeper, clock, clients, _ = _keeper(monkeypatch, [_row(id=i) for i in range(1, 6)])
    _run(keeper.tick())
    assert len(clients) == 1, "пять подключений разом — рывок, который видно Telegram"


def test_window_end_marks_offline_and_lets_the_session_go(monkeypatch):
    keeper, clock, clients, _ = _keeper(monkeypatch, [_row(keep_online_modes=["day"])], minute=12 * 60)

    async def go():
        await keeper.tick()

        async def night(row, now_utc):
            return 23 * 60
        keeper._local_minute = night
        clock.t += ko.TICK_S
        await keeper.tick()

    _run(go())
    c = clients[0]
    assert c.statuses == [False, True], "закрытое окно — отметка «не в сети», как закрытое приложение"
    assert c.disconnects == 1 and keeper.accs[11].state == "waiting"


def test_mixed_goes_online_and_offline_by_itself(monkeypatch):
    keeper, clock, clients, _ = _keeper(monkeypatch, [_row(keep_online_modes=["mixed"])],
                                        minute=3 * 60)

    async def go():
        for _ in range(int(6 * 3600 / ko.TICK_S)):
            await keeper.tick()
            clock.t += ko.TICK_S

    _run(go())
    statuses = [s for c in clients for s in c.statuses]
    assert statuses.count(True) >= 3, "за шесть часов смешанный режим не зашёл и не вышел ни разу"
    assert statuses.count(False) >= statuses.count(True)
    assert len(clients) <= 2, "между заходами подключение держится, а не переоткрывается"


def test_unchecked_modes_release_the_connection(monkeypatch):
    keeper, clock, clients, pool = _keeper(monkeypatch, [_row()])

    async def go():
        await keeper.tick()
        pool.rows = []
        clock.t += ko.REFRESH_S
        await keeper.tick()

    _run(go())
    assert clients[0].statuses == [False, True] and clients[0].disconnects == 1
    assert 11 not in keeper.accs


def test_three_failures_alert_the_owner_once(monkeypatch):
    keeper, clock, clients, _ = _keeper(monkeypatch, [_row()])
    alerts = []

    async def fail(a, row):
        raise ConnectionError("сеть")

    async def alert(row, note):
        alerts.append(note)

    keeper._connect = fail
    keeper._alert = alert

    async def go():
        for _ in range(6):
            await keeper.tick()
            clock.t += 1000

    _run(go())
    assert alerts == ["нет связи с Telegram"]
    assert keeper.accs[11].state == "error"


def test_sharded_executor_keeps_nobody(monkeypatch):
    monkeypatch.setenv("OP_SHARDED_EXECUTOR", "1")
    keeper, clock, clients, _ = _keeper(monkeypatch, [_row()])
    _run(keeper.tick())
    assert clients == [] and keeper.accs[11].state == "paused"


# ── Уступка сессии ───────────────────────────────────────────────────────────

class _FakeTg:
    def __init__(self):
        self.connected = True

    def is_connected(self):
        return self.connected

    async def disconnect(self):
        self.connected = False


def test_soft_holder_gives_the_session_to_a_separate_connection():
    async def go():
        await shared_sessions.close_all()
        tg = _FakeTg()

        async def connect():
            return tg

        entry = await shared_sessions.acquire("k1", 1, connect)
        given = []

        async def on_yield():
            given.append(1)
            shared_sessions.release(entry)

        shared_sessions.register_soft("k1", 1, on_yield)
        ok = await shared_sessions.yield_soft("k1")
        return ok, given, tg.connected, shared_sessions.holders("k1")

    ok, given, connected, holders = _run(go())
    assert ok and given == [1]
    assert not connected and holders == 0, "подключение должно закрыться сразу, а не через простой"


def test_soft_holder_does_not_break_a_working_operation():
    async def go():
        await shared_sessions.close_all()
        tg = _FakeTg()

        async def connect():
            return tg

        await shared_sessions.acquire("k2", 1, connect)   # операция
        entry = await shared_sessions.acquire("k2", 1, connect)  # присутствие
        called = []

        async def on_yield():
            called.append(1)

        shared_sessions.register_soft("k2", 7, on_yield)
        ok = await shared_sessions.yield_soft("k2")
        shared_sessions.unregister_soft("k2", 7)
        await shared_sessions.close_all()
        return ok, called, entry

    ok, called, _ = _run(go())
    assert not ok and called == [], "подключение операции не отнимается"


def test_health_check_asks_the_soft_holder_first(monkeypatch):
    """Проверка здоровья не получает «сессия занята», если держит только присутствие."""
    from services import account_manager as am
    asked = []
    state = {"free": False}

    def try_acquire(key, hold=None):
        return state["free"]

    async def yield_soft(key):
        asked.append(key)
        state["free"] = True
        return True

    monkeypatch.setattr(am, "_try_acquire_session", try_acquire)
    monkeypatch.setattr(shared_sessions, "yield_soft", yield_soft)

    def boom(*a, **k):
        raise RuntimeError("дошли до подключения")

    monkeypatch.setattr(am, "_make_client", boom)
    res = _run(am.check_account_status_full("x" * 40, {"id": 1}, check_spambot=False))
    assert asked, "проверка не попросила держатель присутствия уступить"
    assert not res.get("session_busy")


def test_busy_wait_asks_the_soft_holder_before_waiting(monkeypatch):
    from services import account_manager as am
    state = {"free": False, "asked": 0}
    slept = []

    def try_acquire(key, hold=None):
        return state["free"]

    async def yield_soft(key):
        state["asked"] += 1
        state["free"] = True
        return True

    async def fake_sleep(s):
        slept.append(s)

    class _C:
        _infragram_transport = "direct"

        def is_connected(self):
            return True

        async def disconnect(self):
            return None

    async def connect_and_track(client, device, action):
        return None

    monkeypatch.setattr(am, "_try_acquire_session", try_acquire)
    monkeypatch.setattr(shared_sessions, "yield_soft", yield_soft)
    monkeypatch.setattr(am, "_make_client", lambda *a, **k: _C())
    monkeypatch.setattr(am, "_connect_and_track", connect_and_track)
    monkeypatch.setattr(am, "_note_session_holder", lambda *a, **k: None)
    monkeypatch.setattr(am, "_bind_session_release", lambda *a, **k: None)

    async def mark_online(c, **k):
        return True

    monkeypatch.setattr(am, "mark_online", mark_online)
    monkeypatch.setattr(am.asyncio, "sleep", fake_sleep)
    client = _run(am.connect_client("x" * 40, {"id": 1}, _no_share=True))
    assert isinstance(client, _C)
    assert state["asked"] == 1 and slept == []


# ── Бот и мини-апп ───────────────────────────────────────────────────────────

def test_bot_mask_round_trip_and_card_text():
    from bot.handlers import keep_online as h
    for modes in ([], ["day"], ["always", "mixed"], list(ko.MODES)):
        assert h.modes_of(h.mask_of(modes)) == modes
    info = ko.describe({"keep_online_modes": ["evening"], "keep_online_state": "error",
                        "keep_online_note": "нет связи <с> Telegram"})
    text = h.card_text({"id": 3, "username": "a<b"}, info)
    assert "вечером (18–24)" in text and "&lt;с&gt;" in text and "@a&lt;b" in text
    assert "Не держится в сети" in text


class _RoutePool:
    def __init__(self, owner=5):
        self.owner = owner
        self.modes: dict[int, list] = {11: []}
        self.queries: list[str] = []

    async def fetchrow(self, q, *a):
        self.queries.append(q)
        acc_id, uid = a[0], a[1]
        if uid != self.owner or acc_id not in self.modes:
            return None
        return {"keep_online_modes": self.modes[acc_id], "keep_online_state": None,
                "keep_online_note": None, "keep_online_seen_at": None}

    async def execute(self, q, *a):
        self.queries.append(q)
        uid, ids, modes = a
        n = 0
        for i in ids:
            if uid == self.owner and i in self.modes:
                self.modes[i] = list(modes)
                n += 1
        return f"UPDATE {n}"

    async def fetch(self, q, *a):
        self.queries.append(q)
        if "GROUP BY pool" in q:
            return [{"name": "eu", "n": 3}]
        if "GROUP BY project" in q:
            return [{"name": "Шоп", "n": 2}]
        if "pool = $2" in q:
            return [{"id": 11, "acc_status": "active"}, {"id": 12, "acc_status": "banned"}]
        return [{"id": 11, "acc_status": "active"}]

    async def fetchval(self, q, *a):
        return 1


def _client(monkeypatch, pool, uid=5):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    import services.mini_app_api as api
    from services import mini_app_keep_online as m

    monkeypatch.setattr(api, "_get_uid", lambda request: uid)
    app = web.Application()
    m.setup_routes(app, pool)
    return TestClient(TestServer(app))


def test_routes_read_and_set_modes_for_own_account_only(monkeypatch):
    pool = _RoutePool()

    async def go():
        async with _client(monkeypatch, pool) as c:
            r = await c.post("/api/miniapp/account/11/keep_online", json={"modes": ["mixed", "day"]})
            body = await r.json()
            assert r.status == 200 and body["keep_online"]["modes"] == ["day", "mixed"]
            bad = await c.post("/api/miniapp/account/11/keep_online", json={"modes": ["night"]})
            assert bad.status == 400
            missing = await c.post("/api/miniapp/account/11/keep_online", json={})
            assert missing.status == 400
            other = await c.get("/api/miniapp/account/99/keep_online")
            assert other.status == 404
            g = await (await c.get("/api/miniapp/accounts/keep_online")).json()
            assert g["pools"] == [{"name": "eu", "count": 3}] and g["projects"][0]["name"] == "Шоп"
            f = await c.post("/api/miniapp/accounts/keep_online",
                             json={"modes": ["always"], "scope": "pool", "value": "eu"})
            fb = await f.json()
            assert f.status == 200 and fb["count"] == 1, fb
            nf = await c.post("/api/miniapp/accounts/keep_online",
                              json={"modes": ["always"], "scope": "pool"})
            assert nf.status == 400

    _run(go())
    assert pool.modes[11] == ["always"]
    # Владелец — в самом запросе, а не только в проверке рядом.
    assert all("owner_id" in q for q in pool.queries)


def test_scope_skips_dead_accounts():
    pool = _RoutePool()
    ids = _run(ko.resolve_scope(pool, 5, "pool", "eu"))
    assert ids == [11]
    assert _run(ko.resolve_scope(pool, 5, "pool", "")) == []
    assert _run(ko.resolve_scope(pool, 5, "nope")) == []
