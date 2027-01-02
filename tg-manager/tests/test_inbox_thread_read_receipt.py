"""Private thread read receipts: failed source is not confirmed empty."""
from __future__ import annotations

import asyncio
import logging
import traceback
from datetime import datetime, timezone

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from services import unified_inbox as ui

OWNER, PEER = 991, 123
MARKER = "synthetic-private-read-failure"
SOURCES = {
    ui.SRC_FLEET: "FROM inbox_messages",
    ui.SRC_VAULT: "FROM vault_messages",
    ui.SRC_BOT: "FROM bot_sales_dialogs d",
    ui.SRC_RELAY: "FROM relay_messages m",
}


@pytest.fixture(autouse=True)
def no_optional_side_effects(monkeypatch):
    from services import campaign_origin, contact_opt_out, customer_orders, peer_night

    async def none(*_a, **_kw):
        return None

    async def empty(*_a, **_kw):
        return {}

    async def false(*_a, **_kw):
        return False

    monkeypatch.setattr(campaign_origin, "for_peer", none)
    monkeypatch.setattr(contact_opt_out, "is_opted_out", false)
    monkeypatch.setattr(customer_orders, "for_peer", none)
    monkeypatch.setattr(peer_night, "night_for", empty)
    monkeypatch.setattr(ui, "_decrypt", lambda enc: enc or "")


class Pool:
    def __init__(self, fail=None, rows=None, failure=RuntimeError):
        self.fail, self.rows, self.failure = fail, rows or {}, failure
        self.reads = []

    async def fetch(self, sql, *args):
        assert args == (OWNER, PEER)
        source = next((k for k, mark in SOURCES.items() if mark in sql), None)
        if source is not None:
            self.reads.append(source)
        if source and source == self.fail:
            if not isinstance(self.failure, type):
                return self.failure
            raise self.failure(MARKER)
        return self.rows.get(source, [])

    async def fetchval(self, sql, *args):
        # telegram_ai_compose._known_peer: owner-bound EXISTS per source,
        # no conversation body is read.
        assert args == (OWNER, PEER)
        source = next((k for k, mark in SOURCES.items() if mark in sql), None)
        if source is not None:
            self.reads.append(source)
        if source and source == self.fail:
            raise self.failure(MARKER) if isinstance(self.failure, type) else RuntimeError(MARKER)
        return bool(self.rows.get(source))


@pytest.mark.parametrize("source", SOURCES)
@pytest.mark.parametrize("failure", [RuntimeError, asyncpg.UndefinedTableError, None, {}, '', ()])
def test_failed_requested_source_has_no_empty_receipt(source, failure, caplog):
    pool = Pool(fail=source, failure=failure)
    caplog.set_level(logging.DEBUG)
    with pytest.raises(ui.ThreadReadUnavailable) as error:
        asyncio.run(ui.get_thread(pool, OWNER, PEER, sources=(source,)))
    assert pool.reads == [source]
    assert MARKER not in "".join(traceback.format_exception(error.value))
    assert MARKER not in caplog.text
    assert "переписка недоступна" in caplog.text
    assert not any(record.exc_info for record in caplog.records)


def test_confirmed_empty_and_excluded_broken_source_remain_normal():
    pool = Pool(fail=ui.SRC_RELAY)
    got = asyncio.run(ui.get_thread(pool, OWNER, PEER, sources=(ui.SRC_FLEET,)))
    assert got["peer_user_id"] == PEER and got["messages"] == []
    assert got["waiting"] is None and got["truncated"] is False
    assert pool.reads == [ui.SRC_FLEET]


def test_known_other_data_does_not_hide_unavailable_requested_source():
    now = datetime.now(timezone.utc)
    row = {"account_id": 1, "msg_date": now, "text_enc": "synthetic", "peer_name": ""}
    pool = Pool(fail=ui.SRC_RELAY, rows={ui.SRC_FLEET: [row]})
    with pytest.raises(ui.ThreadReadUnavailable):
        asyncio.run(ui.get_thread(pool, OWNER, PEER))
    assert pool.reads == list(SOURCES)
    pool = Pool(fail=ui.SRC_RELAY, rows={ui.SRC_FLEET: [row]})
    got = asyncio.run(ui.get_thread(pool, OWNER, PEER, sources=(ui.SRC_FLEET,)))
    assert [m["text"] for m in got["messages"]] == ["synthetic"]


@pytest.mark.parametrize("suffix,method", [
    ("", "GET"), ("/contact", "POST"), ("/ai-draft", "POST"), ("/ai-summary", "POST"),
])
def test_registered_route_fails_before_access_contact_or_model(suffix, method, monkeypatch, caplog):
    from services import ai_inbox_assist, client_access_log, mini_app_api, mini_app_crm
    from services.contacts_hub import repository

    attempts = []

    async def forbidden(*_a, **_kw):
        attempts.append(True)
        raise RuntimeError("Side effect reached after unavailable source")

    monkeypatch.setattr(mini_app_api, "_get_uid", lambda _request: OWNER)
    monkeypatch.setattr(client_access_log, "record", forbidden)
    monkeypatch.setattr(repository, "ensure_contact_by_telegram_id", forbidden)
    for name in ("draft_reply", "summarize", "classify", "load_knowledge", "_reply_context"):
        monkeypatch.setattr(ai_inbox_assist, name, forbidden)

    async def run():
        app = web.Application()
        pool = Pool(fail=ui.SRC_RELAY)
        mini_app_crm.setup_routes(app, pool)
        ai_inbox_assist.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            response = await client.request(method, f"/api/miniapp/inbox/{PEER}{suffix}")
            payload = await response.json()
            assert attempts == [], "No access receipt, contact creation or model call after unavailable source"
            assert response.status == 503
            assert payload["code"] == "timeout"
            assert MARKER not in str(payload)
        assert pool.reads == list(SOURCES)

    asyncio.run(run())
    assert MARKER not in caplog.text


def test_registered_confirmed_empty_route_has_original_receipt(monkeypatch):
    from services import client_access_log, mini_app_api, mini_app_crm
    receipts = []

    async def record(_pool, **kwargs):
        receipts.append(kwargs)
        return True

    monkeypatch.setattr(mini_app_api, "_get_uid", lambda _request: OWNER)
    monkeypatch.setattr(client_access_log, "record", record)

    async def run():
        app = web.Application()
        pool = Pool()
        mini_app_crm.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            response = await client.get(f"/api/miniapp/inbox/{PEER}")
            got = await response.json()
            assert response.status == 200 and got["messages"] == []
            assert got["peer_user_id"] == PEER and got["waiting"] is None
        assert pool.reads == list(SOURCES)

    asyncio.run(run())
    assert len(receipts) == 1
    assert receipts[0]["owner_id"] == OWNER
    assert receipts[0]["client"] == PEER



def test_registered_telegram_compose_read_failure_is_503_before_preview(monkeypatch):
    from services import ai_inbox_assist, mini_app_api, telegram_ai_compose
    attempts = []

    async def forbidden(*_a, **_kw):
        attempts.append(True)
        raise RuntimeError("Unexpected preview")

    monkeypatch.setattr(telegram_ai_compose, "preview", forbidden)
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda _request: OWNER)

    async def run():
        app = web.Application()
        pool = Pool(fail=ui.SRC_RELAY)
        ai_inbox_assist.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            response = await client.post(f"/api/miniapp/inbox/{PEER}/telegram-compose",
                                         json={"action": "tones"})
            payload = await response.json()
            assert response.status == 503 and MARKER not in str(payload)
        assert pool.reads == list(SOURCES)

    asyncio.run(run())
    assert attempts == []


class ContactReceiptPool(Pool):
    """Synthetic owner-scoped identity receipt; no real records or writes."""
    def __init__(self, contact_receipt):
        super().__init__()
        self.contact_receipt = contact_receipt
        self.contact_reads = []

    async def fetch(self, sql, *args):
        if "FROM unified_contacts" in sql:
            assert "WHERE owner_id=$1 AND telegram_user_id=$2" in sql
            assert args == (OWNER, PEER)
            self.contact_reads.append(args)
            if isinstance(self.contact_receipt, type):
                raise self.contact_receipt(MARKER)
            return self.contact_receipt
        if "FROM contact_crm" in sql:
            assert args == (OWNER, "00000000-0000-0000-0000-000000000001")
            return []
        return await super().fetch(sql, *args)


@pytest.mark.parametrize("receipt", [RuntimeError, asyncpg.UndefinedTableError, None, {}, (), ""])
def test_registered_thread_identity_read_failure_is_not_no_contact(receipt, monkeypatch, caplog):
    from services import client_access_log, mini_app_api, mini_app_crm
    views = []

    async def record(_pool, **kw):
        views.append(kw)
        return True

    monkeypatch.setattr(mini_app_api, "_get_uid", lambda _request: OWNER)
    monkeypatch.setattr(client_access_log, "record", record)
    caplog.set_level(logging.DEBUG)

    async def run():
        pool = ContactReceiptPool(receipt)
        app = web.Application()
        mini_app_crm.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            response = await client.get(f"/api/miniapp/inbox/{PEER}")
            payload = await response.json()
            assert response.status == 503
            assert payload["code"] == "timeout"
            assert MARKER not in str(payload)
        assert pool.contact_reads == [(OWNER, PEER)]

    asyncio.run(run())
    assert not views
    assert MARKER not in caplog.text


@pytest.mark.parametrize("receipt,expected", [([], None), ([{"id": "00000000-0000-0000-0000-000000000001", "display_name": "Synthetic"}], "00000000-0000-0000-0000-000000000001")])
def test_registered_thread_identity_confirmed_receipt(receipt, expected, monkeypatch):
    from services import client_access_log, mini_app_api, mini_app_crm
    views = []

    async def record(_pool, **kw):
        views.append(kw)
        return True

    monkeypatch.setattr(mini_app_api, "_get_uid", lambda _request: OWNER)
    monkeypatch.setattr(client_access_log, "record", record)

    async def run():
        pool = ContactReceiptPool(receipt)
        app = web.Application()
        mini_app_crm.setup_routes(app, pool)
        async with TestClient(TestServer(app)) as client:
            response = await client.get(f"/api/miniapp/inbox/{PEER}")
            payload = await response.json()
            assert response.status == 200
            assert payload["contact_id"] == expected
        assert pool.contact_reads == [(OWNER, PEER)]

    asyncio.run(run())
    assert len(views) == 1 and views[0]["owner_id"] == OWNER
