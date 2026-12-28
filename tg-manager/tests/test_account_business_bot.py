"""Бот Infragram — бизнес-бот каждого аккаунта (services/account_business_bot).

Владелец (22.12.2026): каждый аккаунт, подключённый к Infragram, сразу ставит
бота Infragram в «Чат-боты» Telegram Business, чтобы менеджер продаж вёл через
него переписку с клиентами. Здесь — без базы: запрос к Telegram, разбор отказов
(аккаунт без Premium не падает), исполнитель операции и постановка при
подключении аккаунта.
"""
from __future__ import annotations

import asyncio
import sys
import types
from pathlib import Path
from types import SimpleNamespace as N

import pytest

from services import account_business_bot as bb

ROOT = Path(__file__).resolve().parents[1]


def _run(coro):
    return asyncio.run(coro)


class _Kw:
    def __init__(self, **kw):
        self.kw = kw


def _fake_telethon(monkeypatch, *, with_rights: bool):
    """Настоящие сигнатуры запроса для двух версий слоя Telethon."""
    acc_mod = types.ModuleType("telethon.tl.functions.account")
    types_mod = types.ModuleType("telethon.tl.types")
    if with_rights:
        class UpdateConnectedBotRequest(_Kw):
            def __init__(self, bot, recipients, deleted=None, rights=None):
                super().__init__(bot=bot, recipients=recipients, deleted=deleted, rights=rights)
    else:
        class UpdateConnectedBotRequest(_Kw):  # type: ignore[no-redef]
            def __init__(self, bot, recipients, can_reply=None, deleted=None):
                super().__init__(bot=bot, recipients=recipients, can_reply=can_reply,
                                 deleted=deleted)
    acc_mod.UpdateConnectedBotRequest = UpdateConnectedBotRequest
    types_mod.InputBusinessBotRecipients = _Kw
    types_mod.BusinessBotRights = _Kw
    monkeypatch.setitem(sys.modules, "telethon.tl.functions.account", acc_mod)
    monkeypatch.setitem(sys.modules, "telethon.tl.types", types_mod)
    return UpdateConnectedBotRequest


@pytest.mark.parametrize("with_rights", [True, False])
def test_request_lets_the_bot_reply_in_every_private_chat(monkeypatch, with_rights):
    cls = _fake_telethon(monkeypatch, with_rights=with_rights)
    req = bb._connect_request("BOT")
    assert isinstance(req, cls)
    assert req.kw["bot"] == "BOT"
    rec = req.kw["recipients"].kw
    assert rec == {"existing_chats": True, "new_chats": True, "contacts": True,
                   "non_contacts": True}
    assert not req.kw.get("deleted"), "запрос не должен ОТКЛЮЧАТЬ бота"
    if with_rights:
        assert req.kw["rights"].kw == {"reply": True, "read_messages": True}, (
            "права — только отвечать и читать: профиль, подарки и звёзды менеджеру не нужны")
    else:
        assert req.kw["can_reply"] is True


def test_errors_become_reasons_not_crashes():
    premium = type("PremiumAccountRequiredError", (Exception,), {})
    assert bb.classify_error(premium("x"))[0] == bb.NO_PREMIUM
    assert bb.classify_error(Exception("RPCError 400: PREMIUM_ACCOUNT_REQUIRED"))[0] == bb.NO_PREMIUM
    assert bb.classify_error(Exception("BOT_BUSINESS_MISSING (caused by Update)"))[0] \
        == bb.BOT_NOT_BUSINESS
    flood = type("FloodWaitError", (Exception,), {})("wait")
    flood.seconds = 120
    status, reason, secs = bb.classify_error(flood)
    assert (status, secs) == (bb.FLOOD, 120) and "120" in reason
    status, reason, _ = bb.classify_error(RuntimeError("boom"))
    assert status == bb.ERROR and "boom" in reason
    for st in bb.TITLES:
        assert any("а" <= ch <= "я" for ch in bb.TITLES[st].lower()), st


class _Client:
    def __init__(self, premium=True, fail=None):
        self.premium = premium
        self.fail = fail
        self.calls: list = []
        self.disconnected = False

    async def get_me(self):
        return N(premium=self.premium)

    async def get_input_entity(self, name):
        self.calls.append(("resolve", name))
        return "PEER"

    async def __call__(self, req):
        self.calls.append(("request", req))
        if self.fail:
            raise self.fail
        return True

    async def disconnect(self):
        self.disconnected = True


def _patch_client(monkeypatch, client):
    from services import account_manager

    async def _connect(session, acc, action):
        return client
    monkeypatch.setattr(account_manager, "connect_client", _connect)
    monkeypatch.setattr(bb, "_connect_request", lambda peer, *a, **k: ("REQ", peer))


def test_account_without_premium_is_still_asked(monkeypatch):
    """Владелец (23.12.2026): бизнес-бота можно подключить и без Premium.

    Раньше флаг premium=False отсекал аккаунт до запроса, и он навсегда
    получал «нужен Telegram Premium» без единого слова от Telegram."""
    client = _Client(premium=False)
    _patch_client(monkeypatch, client)
    r = _run(bb.connect("s", {"id": 1}, "infragram_bot"))
    assert r["status"] == bb.CONNECTED
    assert ("request", ("REQ", "PEER")) in client.calls, (
        "аккаунту без Premium запрос подключения не отправлен")
    assert client.disconnected


def test_premium_refusal_comes_only_from_telegram(monkeypatch):
    premium = type("PremiumAccountRequiredError", (Exception,), {})
    client = _Client(premium=False, fail=premium("PREMIUM_ACCOUNT_REQUIRED"))
    _patch_client(monkeypatch, client)
    r = _run(bb.connect("s", {"id": 1}, "infragram_bot"))
    assert r["status"] == bb.NO_PREMIUM and "Telegram ответил" in r["reason"]
    assert any(c[0] == "request" for c in client.calls)


def test_premium_account_connects_the_bot(monkeypatch):
    client = _Client(premium=True)
    _patch_client(monkeypatch, client)
    r = _run(bb.connect("s", {"id": 1}, "infragram_bot"))
    assert r["status"] == bb.CONNECTED
    assert ("resolve", "@infragram_bot") in client.calls
    assert ("request", ("REQ", "PEER")) in client.calls
    assert client.disconnected


def test_telegram_refusal_is_returned_not_raised(monkeypatch):
    client = _Client(premium=True, fail=Exception("BOT_BUSINESS_MISSING"))
    _patch_client(monkeypatch, client)
    r = _run(bb.connect("s", {"id": 1}, "infragram_bot"))
    assert r["status"] == bb.BOT_NOT_BUSINESS
    assert client.disconnected


def test_describe_offers_retry_only_when_it_can_help():
    assert bb.describe(None) is None
    ok = bb.describe({"status": bb.CONNECTED, "can_reply": True})
    assert ok["connected"] and not ok["can_retry"] and ok["title"] == "Подключён"
    nop = bb.describe({"status": bb.NO_PREMIUM})
    assert nop["can_retry"] and "Premium" in nop["reason"]
    assert not bb.describe({"status": bb.PENDING})["can_retry"]
    assert bb.describe({"status": "непонятно"})["status"] == bb.ERROR


# ── Исполнитель операции ─────────────────────────────────────────────────────

def _worker(monkeypatch, *, statuses: dict[int, str], business=True, quarantined=(),
            cancel_after: int | None = None):
    from database import db as _dbmod
    from services import op_worker as ow

    journal: list = []
    status_rows: dict[int, tuple] = {}
    connected: list[int] = []

    async def _acc(pool, acc_id, owner_id):
        return {"id": acc_id, "phone": f"+7999{acc_id}", "session_str": "s"}
    monkeypatch.setattr(_dbmod, "get_account_for_telethon", _acc)

    async def _q(pool, acc_id):
        return acc_id in quarantined
    monkeypatch.setattr(ow._infra_mem, "is_account_quarantined", _q)

    async def _claim(acc_id):
        return True
    monkeypatch.setattr(ow, "try_claim_account", _claim)

    async def _release(ids):
        return None
    monkeypatch.setattr(ow, "release_accounts", _release)

    async def _noop(*a, **k):
        return "UPDATE 1"
    monkeypatch.setattr(ow, "_safe_execute", _noop)

    calls = {"n": 0}

    async def _cancelled(pool, op_id):
        calls["n"] += 1
        return cancel_after is not None and calls["n"] > cancel_after
    monkeypatch.setattr(ow, "_is_cancelled", _cancelled)

    async def _done_targets(pool, op_id, **k):
        return set()
    monkeypatch.setattr(ow, "completed_targets", _done_targets)

    async def _jdone(pool, op_id, step, target, message=None, acc_id=None):
        journal.append(("ok", target, message))
        return True
    monkeypatch.setattr(ow, "_journal_done", _jdone)

    async def _jerr(pool, op_id, step, target, message, log_ctx="", where=""):
        journal.append(("error", target, message))
    monkeypatch.setattr(ow, "_journal_error", _jerr)

    async def _set(pool, acc_id, status, reason=None, **kw):
        status_rows[acc_id] = (status, reason)
    monkeypatch.setattr(bb, "set_status", _set)

    async def _release(pool, ids, reason):
        for i in ids:
            if status_rows.get(i, ("pending",))[0] == "pending":
                status_rows[i] = (bb.ERROR, reason)
    monkeypatch.setattr(bb, "release_pending", _release)

    from services.op_drivers import business_bot as drv

    async def _no_pause():
        return None
    monkeypatch.setattr(drv, "_business_bot_pause", _no_pause)

    async def _connect(session, acc, username, **kw):
        connected.append(acc["id"])
        st = statuses[acc["id"]]
        return {"status": st, "reason": bb._DEFAULT_REASON.get(st, ""), "flood_wait": 0}
    monkeypatch.setattr(bb, "connect", _connect)

    class _Bot:
        async def get_me(self):
            return N(id=1, username="infragram_bot", can_connect_to_business=business)
    return ow, _Bot(), journal, status_rows, connected


def test_executor_connects_premium_and_marks_the_rest_with_a_reason(monkeypatch):
    ow, bot, journal, rows, connected = _worker(
        monkeypatch, statuses={1: bb.CONNECTED, 2: bb.NO_PREMIUM, 3: bb.CONNECTED},
        quarantined={3})
    res = _run(ow._exec_business_bot_connect(None, bot, 42, 777, {"account_ids": [1, 2, 3]}))
    assert connected == [1, 2], "карантинный аккаунт трогать нельзя"
    assert rows[1][0] == bb.CONNECTED
    assert rows[2][0] == bb.NO_PREMIUM and "Premium" in rows[2][1]
    assert rows[3][0] == bb.DEFERRED
    assert ("ok", "account:1", "Бот Infragram подключён как бизнес-бот") in journal
    assert any(j[0] == "error" and j[1] == "account:2" and "Premium" in j[2] for j in journal)
    assert any(j[0] == "error" and j[1] == "account:3" for j in journal)
    assert res["status"] == "partial" and res["ok"] == 1, res
    assert "1 из 3" in res["summary"]


def test_bot_without_business_mode_touches_no_account(monkeypatch):
    ow, bot, journal, rows, connected = _worker(
        monkeypatch, statuses={1: bb.CONNECTED}, business=False)
    res = _run(ow._exec_business_bot_connect(None, bot, 42, 777, {"account_ids": [1]}))
    assert connected == [], "без бизнес-режима у бота аккаунты не подключаем вовсе"
    assert rows[1][0] == bb.BOT_NOT_BUSINESS
    assert res["status"] == "failed" and "BotFather" in res["summary"]


def test_every_account_connected_is_done(monkeypatch):
    ow, bot, journal, rows, connected = _worker(
        monkeypatch, statuses={1: bb.CONNECTED, 2: bb.CONNECTED})
    res = _run(ow._exec_business_bot_connect(None, bot, 42, 777, {"account_ids": [1, 2]}))
    assert res["status"] == "done" and res["ok"] == 2


def test_canary_stops_after_a_run_of_unexpected_errors(monkeypatch):
    """Три неожиданные ошибки подряд — дальше по флоту не идём."""
    statuses = {i: bb.ERROR for i in range(1, 7)}
    statuses[1] = bb.NO_PREMIUM  # «нет Premium» — не поломка, серию не начинает
    ow, bot, journal, rows, connected = _worker(monkeypatch, statuses=statuses)
    for i in range(1, 7):
        rows[i] = (bb.PENDING, None)
    res = _run(ow._exec_business_bot_connect(None, bot, 42, 777,
                                             {"account_ids": list(range(1, 7))}))
    assert connected == [1, 2, 3, 4], f"после {bb.CANARY_ERRORS} ошибок подряд пошли дальше: {connected}"
    assert res["status"] == "failed" and "Остановлено" in res["summary"]
    assert rows[5][0] == bb.ERROR and rows[6][0] == bb.ERROR, (
        "нетронутые аккаунты остались «подключается» навсегда")


def test_stop_releases_the_accounts_not_reached(monkeypatch):
    ow, bot, journal, rows, connected = _worker(
        monkeypatch, statuses={1: bb.CONNECTED, 2: bb.CONNECTED, 3: bb.CONNECTED},
        cancel_after=1)
    for i in (2, 3):
        rows[i] = (bb.PENDING, None)
    res = _run(ow._exec_business_bot_connect(None, bot, 42, 777, {"account_ids": [1, 2, 3]}))
    assert res["status"] == "cancelled" and connected == [1]
    assert rows[2][0] == bb.ERROR and rows[3][0] == bb.ERROR


def test_bulk_route_and_line_on_the_accounts_screen():
    from tests.miniapp_source import miniapp_source
    routes = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text(encoding="utf-8")
    assert "GET /api/miniapp/accounts/business_bot" in routes
    assert "POST /api/miniapp/accounts/business_bot/connect_all" in routes
    src = miniapp_source()
    assert "void loadAccBizBot();" in src, "строка не загружается вместе с экраном «Аккаунты»"
    assert "askConfirm(`Подключить бота Infragram бизнес-ботом на ${n}" in src, (
        "массовое подключение без подтверждения с числом аккаунтов")
    # Массово не перебиваем бота, снятого на аккаунте руками.
    assert bb.DISABLED not in bb.BULK_STATUSES, "бота, снятого на аккаунте руками, массово не ставим"
    assert bb.NO_PREMIUM in bb.BULK_STATUSES, (
        "аккаунты с прежней пометкой «нужен Premium» кнопка обязана взять снова")
    assert bb.CONNECTED not in bb.BULK_STATUSES and bb.PENDING not in bb.BULK_STATUSES


def test_operation_is_registered_and_dispatched():
    from services import onboarding, operation_bus
    from services import op_worker as ow

    assert bb.OP_TYPE in operation_bus.OP_REGISTRY
    src = (ROOT / "services" / "op_worker.py").read_text(encoding="utf-8")
    assert f'"{bb.OP_TYPE}": _dispatch_business_bot_connect' in src
    assert callable(ow._exec_business_bot_connect)
    # Платформа ставит её сама — это не «первый результат» владельца.
    assert bb.OP_TYPE in onboarding.SYSTEM_OP_TYPES


# ── Постановка при подключении аккаунта ─────────────────────────────────────

def test_new_account_schedules_the_bot_reimport_only_if_missing(monkeypatch):
    from services import account_connected
    from services.contacts_hub import device_sync

    seen: list = []

    async def _contacts(pool, owner, acc):
        seen.append(("contacts", acc))

    async def _bot(pool, owner, acc):
        seen.append(("business_bot", acc))

    async def _bot_if_missing(pool, owner, acc):
        seen.append(("business_bot_if_missing", acc))
    monkeypatch.setattr(device_sync, "schedule_for_new_account", _contacts)
    monkeypatch.setattr(bb, "schedule_for_new_account", _bot)
    monkeypatch.setattr(bb, "schedule_if_not_connected", _bot_if_missing)
    _run(account_connected.schedule_for_new_account(None, 5, 7, True))
    _run(account_connected.schedule_for_new_account(None, 5, 8, False))
    assert seen == [("contacts", 7), ("business_bot", 7),
                    ("contacts", 8), ("business_bot_if_missing", 8)], (
        "переимпорт аккаунта без бизнес-бота его так и не подключал")


def test_the_single_account_write_goes_through_the_hook():
    src = (ROOT / "database" / "repos" / "accounts.py").read_text(encoding="utf-8")
    i = src.index("async def upsert_tg_account(")
    body = src[i:src.find("\nasync def ", i + 1)]
    assert "from services.account_connected import schedule_for_new_account" in body
    assert 'schedule_for_new_account(pool, owner_id, acc_id, row["created"])' in body


def test_schedule_goes_through_the_operation_bus_and_marks_pending(monkeypatch):
    from services import operation_bus

    seen, marked = [], []

    async def _submit(pool, owner, op_type, params, **kw):
        seen.append((owner, op_type, params, kw.get("total_items")))
        return 91

    async def _set(pool, acc_id, status, reason=None, **kw):
        marked.append((acc_id, status))
    monkeypatch.setattr(operation_bus, "submit", _submit)
    monkeypatch.setattr(bb, "set_status", _set)
    assert _run(bb.schedule(None, 5, [7, 7, 3])) == 91
    assert seen == [(5, bb.OP_TYPE, {"account_ids": [3, 7]}, 2)]
    assert marked == [(3, bb.PENDING), (7, bb.PENDING)]


def test_schedule_failure_never_breaks_connect(monkeypatch):
    from services import operation_bus

    async def _boom(*a, **k):
        raise RuntimeError("очередь недоступна")
    monkeypatch.setattr(operation_bus, "submit", _boom)
    assert _run(bb.schedule(None, 5, [7])) is None


def test_retry_schedule_is_bounded_and_respects_telegram():
    """Самовосстановление: пауза Telegram — не раньше, чем он просил; сбой —
    с растущим интервалом; после MAX_AUTO_ATTEMPTS — ждём человека."""
    assert bb.retry_delay_s(bb.FLOOD, 1, flood_wait=7200) >= 7200
    assert bb.retry_delay_s(bb.DEFERRED, 1) == 3600
    e1, e2, e3 = (bb.retry_delay_s(bb.ERROR, n) for n in (1, 2, 3))
    assert e1 < e2 < e3 <= 3 * 86400
    assert bb.retry_delay_s(bb.ERROR, bb.MAX_AUTO_ATTEMPTS + 1) is None
    assert bb.retry_delay_s(bb.NO_PREMIUM, 1) == 86400
    for st in (bb.CONNECTED, bb.DISABLED, bb.PENDING, bb.BOT_NOT_BUSINESS):
        assert bb.retry_delay_s(st, 1) is None, st


def test_sweep_runs_in_the_background():
    src = (ROOT / "main.py").read_text(encoding="utf-8")
    assert '_resilient("business_bot_sweep", account_business_bot.run, pool, bot)' in src


def test_botfather_steps_are_told_where_the_owner_looks():
    assert "Business Mode" in bb._DEFAULT_REASON[bb.BOT_NOT_BUSINESS]
    from tests.miniapp_source import miniapp_source
    src = miniapp_source()
    assert "@BotFather → /mybots" in src, "экран «Аккаунты» не говорит, как включить бизнес-режим"
