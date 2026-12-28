"""Присмотр за бизнес-ботом аккаунтов (services/business_bot_watch) — без базы.

Что держим:
  • тревога владельцу только из «Подключён»: сняли бота → off, отняли право
    отвечать → no_reply; своё отключение кнопкой и первое подключение — молча;
  • «кого видит бот» доходит до Telegram получателями updateConnectedBot, а
    «Отключить» — запросом с deleted;
  • карточка показывает права по-русски и подсвечивает лишние;
  • исполнитель с action=off снимает бота и ставит «Отключён в Infragram» ДО
    запроса (иначе ответ Telegram стал бы ложной тревогой);
  • сообщение от другого аккаунта флота менеджеру продаж не уходит.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace as N

import pytest

from services import account_business_bot as bb
from services import business_bot_watch as watch


def _run(coro):
    return asyncio.run(coro)


@pytest.mark.parametrize(("prev", "prev_reply", "enabled", "reply", "want"), [
    (bb.CONNECTED, True, False, False, "off"),
    (bb.CONNECTED, True, True, False, "no_reply"),
    (bb.CONNECTED, False, True, False, None),   # права и не было — не новость
    (bb.CONNECTED, True, True, True, None),
    (bb.OFF, False, False, False, None),         # отключили сами кнопкой
    (bb.PENDING, False, True, True, None),       # первое подключение
    (None, False, False, False, None),
    (bb.DISABLED, False, False, False, None),    # уже знали
])
def test_alert_only_from_connected(prev, prev_reply, enabled, reply, want):
    assert bb.alert_for(prev, prev_reply, enabled, reply) == want


def test_alert_is_not_sent_once_the_bot_is_back():
    assert watch.alert_still_true("off", bb.DISABLED, False)
    assert not watch.alert_still_true("off", bb.CONNECTED, True)
    assert watch.alert_still_true("no_reply", bb.CONNECTED, False)
    assert not watch.alert_still_true("no_reply", bb.CONNECTED, True)
    assert not watch.alert_still_true("other", bb.CONNECTED, False)


def test_alert_text_names_the_account_and_escapes_it():
    t = watch.alert_text("off", "<script>")
    assert "&lt;script&gt;" in t and "<script>" not in t
    assert "Подключить снова" in t
    assert "право отвечать" in watch.alert_text("no_reply", "@acc")


@pytest.mark.parametrize(("scope", "flags"), [
    (bb.SCOPE_ALL, {"existing_chats", "new_chats", "contacts", "non_contacts"}),
    (bb.SCOPE_STRANGERS, {"non_contacts"}),
    (bb.SCOPE_NEW, {"new_chats"}),
    (None, {"existing_chats", "new_chats", "contacts", "non_contacts"}),
    ("garbage", {"existing_chats", "new_chats", "contacts", "non_contacts"}),
])
def test_scope_reaches_telegram_as_recipients(monkeypatch, scope, flags):
    from tests.test_account_business_bot import _fake_telethon
    _fake_telethon(monkeypatch, with_rights=True)
    req = bb._connect_request("PEER", scope)
    assert {k for k, v in req.kw["recipients"].kw.items() if v} == flags
    assert not req.kw.get("deleted")
    assert req.kw["rights"].kw == {"reply": True, "read_messages": True}


@pytest.mark.parametrize("with_rights", [True, False])
def test_off_is_a_deleted_request(monkeypatch, with_rights):
    from tests.test_account_business_bot import _fake_telethon
    _fake_telethon(monkeypatch, with_rights=with_rights)
    req = bb._connect_request("PEER", bb.SCOPE_ALL, deleted=True)
    assert req.kw["deleted"] is True
    assert not req.kw.get("rights") and not req.kw.get("can_reply")


def test_card_shows_rights_and_flags_the_extra_ones():
    d = bb.describe({"status": bb.CONNECTED, "can_reply": True, "scope": "strangers",
                     "rights": {"can_reply": True, "can_read_messages": True,
                                "can_transfer_stars": True, "can_edit_bio": False,
                                "unknown_flag": True}})
    assert d["rights"] == ["отвечать", "читать сообщения"]
    assert d["extra_rights"] == ["переводить звёзды"]
    assert d["scope"] == "strangers" and d["scope_title"] == bb.SCOPES["strangers"]
    assert d["can_disconnect"] and not d["can_retry"]
    assert [s["key"] for s in d["scopes"]] == list(bb.SCOPES)


def test_card_for_off_offers_to_connect_again():
    d = bb.describe({"status": bb.OFF})
    assert d["title"] == "Отключён в Infragram"
    assert d["can_retry"] and not d["can_disconnect"]
    assert d["scope"] == bb.SCOPE_ALL and d["rights"] == []


def test_rights_snapshot_may_come_as_json_text():
    assert bb.rights_view('{"can_reply": true}') == (["отвечать"], [])
    assert bb.rights_view("not json") == ([], [])


def test_gone_errors():
    assert watch.is_gone_error(Exception("Bad Request: BUSINESS_CONNECTION_INVALID"))
    assert watch.is_gone_error(Exception("Bad Request: business connection not found"))
    assert not watch.is_gone_error(Exception("Timeout"))


def test_rights_of_reads_both_api_shapes():
    new = N(rights=N(can_reply=True, can_read_messages=True, junk="x"))
    assert watch.rights_of(new) == {"can_reply": True, "can_read_messages": True}
    assert watch.can_reply_of(new)
    old = N(rights=None, can_reply=False)
    assert watch.rights_of(old) == {"can_reply": False}
    assert not watch.can_reply_of(old)


def test_scope_body_is_checked():
    from services.mini_app_business_bot import parse_scope
    assert parse_scope({"scope": "new"}) == "new"
    assert parse_scope({"scope": "everyone"}) is None
    assert parse_scope({"scope": 1}) is None
    assert parse_scope(None) is None


def test_off_and_reconnect_are_not_mass_actions():
    """«Отключён в Infragram» не подхватывают ни повтор, ни «Подключить ко всем»,
    ни переимпорт — только кнопка «Подключить снова»."""
    assert bb.OFF not in bb.BULK_STATUSES
    assert bb.OFF not in bb._RETRY_BASE_S

    class _Pool:
        async def fetchval(self, *a):
            return bb.OFF
    assert _run(bb.schedule_if_not_connected(_Pool(), 1, 2)) is None


# ── Исполнитель: «Отключить» ─────────────────────────────────────────────────

def _off_worker(monkeypatch, result_status):
    from database import db as _dbmod
    from services import op_worker as ow
    from services.op_drivers import business_bot as drv

    order: list = []
    journal: list = []

    async def _acc(pool, acc_id, owner_id):
        return {"id": acc_id, "phone": "+79990000001", "session_str": "s"}
    monkeypatch.setattr(_dbmod, "get_account_for_telethon", _acc)

    async def _false(*a, **k):
        return False
    monkeypatch.setattr(ow._infra_mem, "is_account_quarantined", _false)
    monkeypatch.setattr(ow, "_is_cancelled", _false)

    async def _true(*a, **k):
        return True
    monkeypatch.setattr(ow, "try_claim_account", _true)

    async def _none(*a, **k):
        return None
    monkeypatch.setattr(ow, "release_accounts", _none)
    monkeypatch.setattr(ow, "_safe_execute", _none)
    monkeypatch.setattr(drv, "_business_bot_pause", _none)

    async def _done(*a, **k):
        return set()
    monkeypatch.setattr(ow, "completed_targets", _done)

    async def _jdone(pool, op_id, step, target, message=None, acc_id=None):
        journal.append(("ok", message))
    monkeypatch.setattr(ow, "_journal_done", _jdone)

    async def _jerr(pool, op_id, step, target, message, *a, **k):
        journal.append(("error", message))
    monkeypatch.setattr(ow, "_journal_error", _jerr)

    async def _set(pool, acc_id, status, reason=None, **kw):
        order.append(("status", status, reason))
    monkeypatch.setattr(bb, "set_status", _set)

    async def _connect(session, acc, username, **kw):
        order.append(("connect", kw.get("deleted")))
        return {"status": result_status, "reason": "сбой", "flood_wait": 0}
    monkeypatch.setattr(bb, "connect", _connect)

    class _Bot:
        async def get_me(self):
            return N(id=1, username="infragram_bot", can_connect_to_business=True)
    return ow, _Bot(), order, journal


def test_off_marks_the_card_before_asking_telegram(monkeypatch):
    ow, bot, order, journal = _off_worker(monkeypatch, bb.OFF)
    res = _run(ow._exec_business_bot_connect(None, bot, 7, 42,
                                             {"account_ids": [5], "action": "off"}))
    assert order[0] == ("status", bb.OFF, None), order
    assert order[1] == ("connect", True)
    assert res["status"] == "done" and "отключён" in res["summary"]
    assert journal == [("ok", "Бот Infragram снят с аккаунта")]


def test_failed_off_keeps_the_bot_connected(monkeypatch):
    ow, bot, order, journal = _off_worker(monkeypatch, bb.ERROR)
    res = _run(ow._exec_business_bot_connect(None, bot, 7, 42,
                                             {"account_ids": [5], "action": "off"}))
    assert order[-1][:2] == ("status", bb.CONNECTED)
    assert "Отключить не вышло" in order[-1][2]
    assert res["status"] == "failed" and journal[0][0] == "error"


def test_off_does_not_need_business_mode(monkeypatch):
    """Снять бота можно и когда у бота выключен бизнес-режим."""
    ow, _bot, order, _journal = _off_worker(monkeypatch, bb.OFF)

    class _Bot:
        async def get_me(self):
            return N(id=1, username="infragram_bot", can_connect_to_business=False)
    res = _run(ow._exec_business_bot_connect(None, _Bot(), 7, 42,
                                             {"account_ids": [5], "action": "off"}))
    assert res["status"] == "done"


def test_schedule_off_does_not_pretend_connecting(monkeypatch):
    from services import operation_bus
    seen: dict = {}

    async def _submit(pool, owner, op_type, params, **kw):
        seen["params"] = params
        return 99
    monkeypatch.setattr(operation_bus, "submit", _submit)

    async def _set(*a, **k):
        raise AssertionError("отключение не должно ставить «Подключается»")
    monkeypatch.setattr(bb, "set_status", _set)
    assert _run(bb.schedule(None, 1, [3], action=bb.ACTION_OFF)) == 99
    assert seen["params"] == {"account_ids": [3], "action": "off"}


# ── Свои — не клиенты ────────────────────────────────────────────────────────

def test_fleet_peer_message_does_not_reach_the_sales_manager(monkeypatch):
    from bot.handlers import fleet_business
    from services import account_sales
    calls: list = []

    async def _peer(pool, conn, uid):
        return uid == 111
    monkeypatch.setattr(watch, "is_fleet_peer", _peer)

    async def _sales(pool, bot, message):
        calls.append(message.from_user.id)
        return True
    monkeypatch.setattr(account_sales, "on_business_message", _sales)

    msg = lambda uid: N(from_user=N(id=uid), business_connection_id="c")  # noqa: E731
    _run(fleet_business.on_fleet_business_message(msg(111), None, None))
    _run(fleet_business.on_fleet_business_message(msg(222), None, None))
    assert calls == [222]


def test_peer_check_failure_still_answers_the_client(monkeypatch):
    from bot.handlers import fleet_business
    from services import account_sales
    calls: list = []

    async def _boom(*a):
        raise RuntimeError("db down")
    monkeypatch.setattr(watch, "is_fleet_peer", _boom)

    async def _sales(pool, bot, message):
        calls.append(1)
        return True
    monkeypatch.setattr(account_sales, "on_business_message", _sales)
    _run(fleet_business.on_fleet_business_message(
        N(from_user=N(id=5), business_connection_id="c"), None, None))
    assert calls == [1]


def test_watch_runs_from_the_business_bot_sweep():
    import inspect
    src = inspect.getsource(bb.run)
    assert "drain_alerts" in src and "reconcile_once" in src and "sweep_once" in src
