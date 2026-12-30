"""Private inbox payloads must not leak through exception log formatting."""
from __future__ import annotations

import asyncio
import logging

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

MARKER = "synthetic-private-client-contents-0435"


def _assert_safe(caplog, label):
    assert label in caplog.text
    assert MARKER not in caplog.text
    assert not any(r.exc_info for r in caplog.records)


@pytest.mark.parametrize("route,source,label,code,status", [
    ("inbox", "list_threads", "inbox_list", "error", 500),
    ("inbox/123", "get_thread", "inbox_thread", "forbidden", 403),
])
def test_inbox_read_route_private_failure(monkeypatch, caplog, route, source, label, code, status):
    from services import mini_app_api, mini_app_crm, unified_inbox

    async def failure(*args, **kwargs):
        raise PermissionError(MARKER) if status == 403 else RuntimeError(MARKER)

    monkeypatch.setattr(mini_app_api, "_get_uid", lambda request: 991)
    monkeypatch.setattr(unified_inbox, source, failure)

    async def run():
        app = web.Application()
        mini_app_crm.setup_routes(app, object())
        async with TestClient(TestServer(app)) as client:
            response = await client.get("/api/miniapp/" + route)
            assert response.status == status
            payload = await response.json()
            assert payload["code"] == code and MARKER not in str(payload)

    asyncio.run(run())
    _assert_safe(caplog, label)


def test_optional_refusal_annotation_failure_preserves_list(monkeypatch, caplog):
    from services import mini_app_api, mini_app_crm, refusal_words, unified_inbox

    async def listing(*args, **kwargs):
        return {"threads": [], "total": 0}

    async def failure(*args, **kwargs):
        raise RuntimeError(MARKER)

    monkeypatch.setattr(mini_app_api, "_get_uid", lambda request: 991)
    monkeypatch.setattr(unified_inbox, "list_threads", listing)
    monkeypatch.setattr(refusal_words, "mark_threads", failure)

    async def run():
        app = web.Application()
        mini_app_crm.setup_routes(app, object())
        async with TestClient(TestServer(app)) as client:
            response = await client.get("/api/miniapp/inbox")
            assert response.status == 200 and (await response.json())["threads"] == []

    asyncio.run(run())
    _assert_safe(caplog, "inbox_list: просьбы не писать не проверены")


def test_failed_source_and_decryption_are_diagnostic_only(caplog):
    from services import unified_inbox

    class Pool:
        async def fetch(self, *args):
            raise asyncpg.DataError(MARKER)

    caplog.set_level(logging.DEBUG)
    assert asyncio.run(unified_inbox._safe(Pool(), "SELECT 1")) == []

    def broken_decrypt(_):
        raise ValueError(MARKER)

    rows = [{"name": "Sample", "waiting": True, "last_text_enc": "synthetic"}]
    assert unified_inbox.search_threads(rows, "Sample", decrypt=broken_decrypt) == rows
    assert unified_inbox.filter_by_intent(rows, "purchase", decrypt=broken_decrypt,
                                          classify=lambda _: "unknown") == []
    _assert_safe(caplog, "unified_inbox: источник недоступен")
    assert "текст не расшифрован" in caplog.text


def test_failed_access_audit_does_not_log_client_details(caplog):
    from services import client_access_log

    class Pool:
        async def execute(self, *args):
            raise RuntimeError(MARKER)

    assert not asyncio.run(client_access_log.record(
        Pool(), owner_id=991, actor_id=991, client=123, why=MARKER))
    _assert_safe(caplog, "client_access_log: запись не легла")


def test_failed_refusal_registry_does_not_log_private_keys(monkeypatch, caplog):
    from services import contact_opt_out, refusal_words

    async def failure(*args, **kwargs):
        raise ValueError(MARKER)

    monkeypatch.setattr(contact_opt_out, "load_opted_out", failure)
    rows = [{"peer_user_id": 123, "last_text": "не пишите мне"}]
    asyncio.run(refusal_words.mark_threads(object(), 991, rows))
    assert "refusal" not in rows[0] and "opted_out" not in rows[0]
    _assert_safe(caplog, "refusal_words: реестр")


@pytest.mark.parametrize("kind", ["optout", "peer_night", "campaign", "orders"])
def test_nested_inbox_read_failures_keep_data_private(monkeypatch, caplog, kind):
    import traceback
    from services import campaign_origin, contact_opt_out, customer_orders, peer_night

    class Pool:
        calls = 0

        async def execute(self, *args):
            return "OK"

        async def fetch(self, *args):
            self.calls += 1
            raise asyncpg.DataError(MARKER)

        fetchrow = fetch

    async def no_sleep(_):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    pool = Pool()
    if kind == "optout":
        with pytest.raises(contact_opt_out.OptOutUnreadable) as exc:
            asyncio.run(contact_opt_out.load_opted_out(pool, 991, strict=True))
        assert pool.calls == 2
        assert MARKER not in "".join(traceback.format_exception(exc.value))
        assert asyncio.run(contact_opt_out.load_opted_out(pool, 991, strict=False)) == set()
        assert pool.calls == 4
        label = "реестр «не писать» НЕ ПРОЧИТАН"
    elif kind == "peer_night":
        assert asyncio.run(peer_night.night_for(pool, 991, [123])) == {}
        label = "peer_night: часы собеседников не прочитаны"
    elif kind == "campaign":
        assert asyncio.run(campaign_origin.for_peer(pool, 991, 123)) is None
        label = "campaign_origin.for_peer"
    else:
        assert asyncio.run(customer_orders.for_peer(pool, 991, 123)) is None
        label = "customer_orders.for_peer"
    _assert_safe(caplog, label)


def test_dedup_read_failure_blocks_reminder_without_private_log(caplog):
    from database import db

    class Pool:
        async def fetch(self, *args):
            raise asyncpg.DataError(MARKER)

    assert asyncio.run(db.notify_dedup_seen(Pool(), 991, ["synthetic"], 86400)) is None
    _assert_safe(caplog, "notify_dedup_seen")
