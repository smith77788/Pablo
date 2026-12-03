"""Блокировка каналов Telegram видна системе, а волна блокировок — одним алертом.

Жалоба владельца (03.12.2026): Telegram блокирует ресурсы пачками — канал у
подписчиков показывается как «Этот канал недоступен, так как нарушал правила
Telegram», — а система продолжает считать его живым.

Причина. Заблокированный канал НЕ отвечает ошибкой: GetFullChannel отдаёт его
карточку, только с флагом `restricted` и причиной `restriction_reason`
(platform="all", reason="terms"). Сверка (`drift_detector`) считала любой
ответ признаком жизни, флаг не читал никто, и в забаненный канал продолжали
идти автопосты и рассылки.
"""
from __future__ import annotations

import inspect
import os
from datetime import datetime, timedelta, timezone

import pytest

from database import db
from services import tg_block

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _flat(q: str) -> str:
    return " ".join(str(q).split())


# ── Вердикт ──────────────────────────────────────────────────────────────────

def test_terms_ban_on_all_platforms_is_a_block():
    v = tg_block.block_verdict(True, [{
        "platform": "all", "reason": "terms",
        "text": "This channel can't be displayed because it violated "
                "Telegram's Terms of Service."}])
    assert v["blocked"] is True and v["partial"] is False
    # Владелец английского не читает — причина переводится, а не копируется.
    assert v["reason"] == "нарушение правил Telegram"


def test_platform_only_restriction_is_not_a_block():
    """Канал скрыт только в iOS — для остальных он работает, из работы не убираем."""
    v = tg_block.block_verdict(True, [{"platform": "ios", "reason": "porn"}])
    assert v["blocked"] is False and v["partial"] is True
    assert "iOS" in v["reason"]


def test_restricted_without_reasons_is_a_block():
    assert tg_block.block_verdict(True, [])["blocked"] is True


def test_not_restricted_is_never_a_block():
    assert tg_block.block_verdict(False, [{"platform": "all", "reason": "terms"}]) == {
        "blocked": False, "partial": False, "reason": ""}


def test_verdict_reads_telethon_objects_too():
    class _R:
        platform, reason, text = "all", "copyright", ""
    assert tg_block.block_verdict(True, [_R()])["reason"] == "нарушение авторских прав"


# ── Волна ────────────────────────────────────────────────────────────────────

def test_wave_needs_several_resources():
    assert not tg_block.decide_wave(tg_block.WAVE_MIN_RESOURCES - 1)
    assert tg_block.decide_wave(tg_block.WAVE_MIN_RESOURCES)


def test_same_wave_is_not_repeated_until_it_grows():
    n = tg_block.WAVE_MIN_RESOURCES
    assert not tg_block.decide_wave(n + 1, last_total=n, last_age_hours=0.5)
    assert tg_block.decide_wave(n + n, last_total=n, last_age_hours=0.5)
    assert tg_block.decide_wave(n, last_total=n,
                                last_age_hours=tg_block.WAVE_REPEAT_HOURS)


def test_wave_alert_says_how_many_fell_at_once():
    text = tg_block.build_wave_alert(blocked_channels=4, lost_channels=1,
                                     dead_bots=2, names=["<Канал>", "@bot"])
    assert "Упало 7 ресурсов разом" in text
    assert "4 канала заблокированы" in text and "2 бота перестали" in text
    assert "&lt;Канал&gt;" in text, "имя из Telegram — данные, его экранируем"


def test_describe_block_for_screen():
    at = datetime.now(timezone.utc) - timedelta(minutes=5)
    d = tg_block.describe_block({"tg_blocked_at": at, "tg_block_reason": "спам"})
    assert d["label"] == "⛔️ Заблокирован Telegram" and d["reason"] == "спам"
    assert d["minutes"] == 5
    assert tg_block.describe_block({"tg_blocked_at": None}) is None


# ── Сверка каналов видит блокировку ──────────────────────────────────────────

class _Pool:
    def __init__(self, channels, accounts, *, blocked_before=()):
        self.channels = channels
        self.accounts = accounts
        self.blocked = set(blocked_before)
        self.executed: list[tuple[str, tuple]] = []

    async def fetch(self, q, *a):
        return self.channels if "FROM managed_channels mc" in q else []

    async def fetchrow(self, q, *a):
        if "FROM tg_accounts" in q and "WHERE id=$1" in q:
            acc = self.accounts.get(a[0])
            return acc if acc and acc["owner_id"] == a[1] else None
        return None

    async def fetchval(self, q, *a):
        q = _flat(q)
        self.executed.append((q, a))
        if "SET tg_blocked_at=now()" in q and "tg_blocked_at IS NULL" in q:
            if a[1] in self.blocked:
                return None
            self.blocked.add(a[1])
            return 1
        if "SET tg_blocked_at=NULL" in q:
            if a[1] in self.blocked:
                self.blocked.discard(a[1])
                return 1
            return None
        return None

    async def execute(self, q, *a):
        self.executed.append((_flat(q), a))
        return "UPDATE 1"


def _ch(cid, *, blocked_at=None):
    return {"id": cid, "owner_id": 10, "acc_id": 7, "channel_id": 1000 + cid,
            "title": f"Канал {cid}", "username": "", "about": "",
            "access_hash": 555, "tg_blocked_at": blocked_at}


_ACC = {7: {"id": 7, "owner_id": 10, "session_str": "sess-7", "is_active": True}}
_BANNED = {"restricted": True,
           "restriction_reasons": [{"platform": "all", "reason": "terms", "text": ""}]}


@pytest.fixture
def _drift(monkeypatch):
    from services import account_manager, op_worker, tg_block_watch

    seen: dict = {"notified": [], "waves": [], "removed": []}
    state: dict = {"infos": {}, "restr": {}, "errors": {}}

    async def _fake_info(session_str, ids, **kw):
        if kw.get("errors") is not None:
            kw["errors"].update(state["errors"])
        if kw.get("restrictions") is not None:
            kw["restrictions"].update(state["restr"])
        return dict(state["infos"])

    async def _true(*a, **k):
        return True

    async def _none(*a, **k):
        return None

    async def _notify(pool, bot, uid, pref, text, *a, **k):
        seen["notified"].append((uid, text, k.get("dedup_key")))
        return True

    async def _wave(pool, bot, owner_id):
        seen["waves"].append(owner_id)
        return None

    async def _remove(pool, owner_id, channel_id, *, reason, detail=""):
        seen["removed"].append(channel_id)
        return True

    monkeypatch.setattr(account_manager, "get_channels_full_info", _fake_info)
    monkeypatch.setattr(op_worker, "try_claim_account", _true)
    monkeypatch.setattr(op_worker, "release_accounts", _none)
    monkeypatch.setattr(db, "notify_if_enabled", _notify)
    monkeypatch.setattr(db, "remove_managed_channel", _remove)
    monkeypatch.setattr(tg_block_watch, "check_wave", _wave)
    seen["state"] = state
    return seen


def _info(**extra):
    return {"title": "Канал 1", "username": "", "about": "", "members_count": 10, **extra}


@pytest.mark.asyncio
async def test_banned_channel_that_answers_is_marked_blocked(_drift):
    """Главный регресс: канал ответил, но с флагом блокировки — он НЕ живой."""
    from services import drift_detector as dd

    _drift["state"]["infos"] = {1001: _info(**_BANNED)}
    pool = _Pool([_ch(1)], _ACC)
    await dd._check_all(pool, bot=None)

    marks = [a for q, a in pool.executed if "SET tg_blocked_at=now()" in q]
    assert marks and marks[0][:2] == (10, 1001), (
        "сверка не отметила заблокированный канал — он остаётся «живым»")
    assert marks[0][2] == "нарушение правил Telegram"
    assert len(_drift["notified"]) == 1
    uid, text, key = _drift["notified"][0]
    assert "Канал заблокирован Telegram" in text and key == "channel_tg_blocked:10:1001"
    assert _drift["waves"] == [10]
    assert _drift["removed"] == [], "блокировка — не удаление: канал остаётся в списке"


@pytest.mark.asyncio
async def test_blocked_seen_in_dialogs_is_not_taken_for_gone(_drift):
    """GetFullChannel упал, но в диалогах канал с флагом блокировки — это бан, не «удалён»."""
    from services import drift_detector as dd

    _drift["state"]["errors"] = {1001: "ChannelPrivateError"}
    _drift["state"]["restr"] = {1001: _BANNED}
    pool = _Pool([_ch(1)], _ACC)
    await dd._check_all(pool, bot=None)
    assert any("SET tg_blocked_at=now()" in q for q, _ in pool.executed)
    assert not any("gone_streak = gone_streak + 1" in q for q, _ in pool.executed)


@pytest.mark.asyncio
async def test_many_blocks_at_once_give_one_wave_not_a_flood(_drift):
    from services import drift_detector as dd

    n = tg_block.WAVE_MIN_RESOURCES
    _drift["state"]["infos"] = {1000 + i: {**_info(**_BANNED), "title": f"Канал {i}"}
                                for i in range(1, n + 1)}
    pool = _Pool([_ch(i) for i in range(1, n + 1)], _ACC)
    await dd._check_all(pool, bot=None)
    assert sum("SET tg_blocked_at=now()" in q for q, _ in pool.executed) == n
    assert _drift["notified"] == [], "волна ушла десятком одиночных уведомлений"
    assert _drift["waves"] == [10]


@pytest.mark.asyncio
async def test_already_blocked_channel_is_not_announced_again(_drift):
    from services import drift_detector as dd

    _drift["state"]["infos"] = {1001: _info(**_BANNED)}
    pool = _Pool([_ch(1, blocked_at=datetime.now(timezone.utc))], _ACC,
                 blocked_before={1001})
    await dd._check_all(pool, bot=None)
    assert _drift["notified"] == [] and _drift["waves"] == []


@pytest.mark.asyncio
async def test_unblocked_channel_returns_to_work(_drift):
    from services import drift_detector as dd

    _drift["state"]["infos"] = {1001: _info(restricted=False, restriction_reasons=[])}
    pool = _Pool([_ch(1, blocked_at=datetime.now(timezone.utc))], _ACC,
                 blocked_before={1001})
    await dd._check_all(pool, bot=None)
    assert any("SET tg_blocked_at=NULL" in q for q, _ in pool.executed)
    assert len(_drift["notified"]) == 1 and "снова доступен" in _drift["notified"][0][1]


@pytest.mark.asyncio
async def test_network_error_does_not_mark_block(_drift):
    """Временная ошибка — не блокировка: вердикт выносится только по ответу о канале."""
    from services import drift_detector as dd

    _drift["state"]["errors"] = {1001: "TimeoutError"}
    pool = _Pool([_ch(1)], _ACC)
    await dd._check_all(pool, bot=None)
    assert not any("tg_blocked_at" in q for q, _ in pool.executed)


# ── Чтение флага из Telegram ─────────────────────────────────────────────────

def test_channel_card_carries_restriction_flag():
    from services import account_manager
    src = inspect.getsource(account_manager.get_channels_full_info)
    assert '"restricted": bool(getattr(chat, "restricted", False))' in src
    assert '"restriction_reasons": _restriction_reasons(chat)' in src
    assert "restrictions[eid]" in src, "флаг из обхода диалогов не собирается"


def test_restriction_reasons_from_telethon_object():
    from services import account_manager

    class _R:
        platform, reason, text = "all", "terms", "t"

    class _Chat:
        restriction_reason = [_R()]

    assert account_manager._restriction_reasons(_Chat()) == [
        {"platform": "all", "reason": "terms", "text": "t"}]


# ── Мягкая деградация: заблокированное не берётся в работу ──────────────────

def test_autoposting_skips_blocked_channels():
    from services import channel_admin_runner as r
    src = _flat(inspect.getsource(r._rows))
    assert "_NOT_TG_BLOCKED" in src
    assert "tg_blocked_at IS NOT NULL" in r._NOT_TG_BLOCKED


@pytest.mark.asyncio
async def test_mass_publish_drops_blocked_channels():
    from services import op_worker

    class _P:
        async def fetch(self, q, *a):
            assert "tg_blocked_at IS NOT NULL" in q and a[0] == 10
            return [{"channel_id": 2}]

    assert await op_worker._tg_blocked_channel_ids(_P(), 10, [1, 2, 2]) == {2}
    src = inspect.getsource(op_worker._exec_mass_publish)
    assert "_tg_blocked_channel_ids(" in src
    assert "заблокированных Telegram" in src


# ── Боты: волна вместо шквала одиночных ──────────────────────────────────────

@pytest.mark.asyncio
async def test_many_dead_bots_give_one_wave(monkeypatch):
    from services import auto_responder as ar, tg_block_watch

    n = tg_block.WAVE_MIN_RESOURCES
    rows = [{"bot_id": i, "added_by": 10, "username": f"b{i}", "first_name": "",
             "last_error": "unauthorized", "fail_streak": 5} for i in range(n)]
    sent: list = []
    waves: list = []
    marked: list = []

    class _P:
        async def fetch(self, q, *a):
            return rows

        async def execute(self, q, *a):
            if "dead_notified_at=now()" in q:
                marked.append(a[0])
            return "UPDATE 1"

    async def _notify(*a, **k):
        sent.append(k.get("dedup_key"))
        return True

    async def _wave(pool, bot, owner_id):
        waves.append(owner_id)
        return {"total": n}

    monkeypatch.setattr(db, "notify_if_enabled", _notify)
    monkeypatch.setattr(tg_block_watch, "check_wave", _wave)
    out = await ar.notify_broken_bots(_P(), object())
    assert sent == [], "мёртвые пачкой боты ушли одиночными уведомлениями"
    assert sorted(marked) == list(range(n)), "одиночные не помечены — догонят волну"
    assert waves == [10] and out == 1


# ── Схема и экран ────────────────────────────────────────────────────────────

def test_schema_adds_block_columns_and_waves():
    sql = open(os.path.join(_ROOT, "schema_v404_tg_block_status.sql"),
               encoding="utf-8").read()
    assert "ADD COLUMN IF NOT EXISTS tg_blocked_at" in sql
    assert "ADD COLUMN IF NOT EXISTS tg_block_reason" in sql
    assert "CREATE TABLE IF NOT EXISTS tg_block_waves" in sql


def test_channels_screen_shows_block_and_wave():
    html = open(os.path.join(_ROOT, "mini_app", "index.html"), encoding="utf-8").read()
    assert 'id="chBlocks"' in html and "function renderChBlocks(" in html
    assert "renderChBlocks(d.blocks)" in html
    assert "Заблокирован Telegram" in html
    from services import mini_app_channels
    src = inspect.getsource(mini_app_channels)
    assert '"blocks": blocks' in src and "describe_block(" in src


# ── Замена заблокированного канала — только по кнопке ────────────────────────

def _replace_client(monkeypatch, ch_row, *, pending=None):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from services import mini_app_api, mini_app_channels, operation_bus, tg_block_watch

    submitted: list = []

    async def _fetchrow(pool, q, *a):
        if "FROM managed_channels" in q:
            return ch_row
        if "FROM tg_accounts" in q:
            return {"id": 7}
        return None

    async def _submit(pool, uid, op_type, params, **kw):
        submitted.append((uid, op_type, params))
        return 555

    async def _pending(pool, uid, ch_id):
        return pending

    monkeypatch.setattr(mini_app_api, "_get_uid", lambda request: 10)
    monkeypatch.setattr(mini_app_api, "_safe_fetchrow", _fetchrow)
    monkeypatch.setattr(operation_bus, "submit", _submit)
    monkeypatch.setattr(tg_block_watch, "pending_replacement_op", _pending)
    app = web.Application()
    mini_app_channels.setup_routes(app, object())
    return TestClient(TestServer(app)), submitted


def _blocked_row(**kw):
    return {"channel_id": 1001, "title": "Канал", "username": "", "about": "О канале",
            "type": "channel", "acc_id": 7,
            "tg_blocked_at": datetime.now(timezone.utc), "tg_replaced_by": None, **kw}


async def _post(client, body):
    await client.start_server()
    try:
        r = await client.post("/api/miniapp/channel/1001/replace", json=body)
        return r.status, await r.json()
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_replace_needs_explicit_confirm(monkeypatch):
    client, submitted = _replace_client(monkeypatch, _blocked_row())
    status, _ = await _post(client, {})
    assert status == 400 and submitted == [], "замена ушла без подтверждения"


@pytest.mark.asyncio
async def test_replace_only_blocked_and_not_yet_replaced(monkeypatch):
    client, submitted = _replace_client(monkeypatch, _blocked_row(tg_blocked_at=None))
    assert (await _post(client, {"confirm": True}))[0] == 400
    client, submitted2 = _replace_client(monkeypatch, _blocked_row(tg_replaced_by=2002))
    assert (await _post(client, {"confirm": True}))[0] == 409
    assert submitted == [] and submitted2 == []


@pytest.mark.asyncio
async def test_second_tap_does_not_queue_a_second_channel(monkeypatch):
    client, submitted = _replace_client(monkeypatch, _blocked_row(), pending=444)
    status, body = await _post(client, {"confirm": True})
    assert status == 200 and body["op_id"] == 444 and body["already"] is True
    assert submitted == []


@pytest.mark.asyncio
async def test_replace_queues_one_channel_with_same_identity(monkeypatch):
    client, submitted = _replace_client(monkeypatch, _blocked_row())
    status, body = await _post(client, {"confirm": True})
    assert status == 200 and body["op_id"] == 555
    [(uid, op_type, params)] = submitted
    assert uid == 10 and op_type == "bulk_create_channels"
    assert params["replaces_channel_id"] == 1001 and params["channel_count"] == 1
    assert params["title"] == "Канал" and params["about"] == "О канале"
    assert params["name_mode"] == "none" and params["is_group"] is False
    assert params["account_ids"] == [7]


def test_creation_hands_over_the_channel():
    from services import op_worker
    src = inspect.getsource(op_worker._exec_bulk_create_channels_multi)
    assert 'params.get("replaces_channel_id")' in src
    assert "adopt_replacement(pool, owner_id, int(_replaces), int(ch_id))" in src


def test_screen_offers_replacement_button():
    html = open(os.path.join(_ROOT, "mini_app", "index.html"), encoding="utf-8").read()
    assert "async function replaceBlockedChannel(" in html
    assert "/replace'" in html and "confirm:true" in html
    assert "askConfirm(" in html.split("async function replaceBlockedChannel(")[1][:400]
