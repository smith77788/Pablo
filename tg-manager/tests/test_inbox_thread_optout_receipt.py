"""Owner-scoped opt-out receipt cannot be silently replaced by False."""
from __future__ import annotations

import asyncio
import traceback

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from services import contact_opt_out as coo, unified_inbox as ui

OWNER, OTHER, PEER = 991, 992, 123
MARKER = "synthetic-private-registry-read"


@pytest.fixture(autouse=True)
def no_unrelated_metadata(monkeypatch):
    from services import campaign_origin, customer_orders, peer_night

    async def none(*_a, **_kw):
        return None

    async def empty(*_a, **_kw):
        return {}

    monkeypatch.setattr(campaign_origin, "for_peer", none)
    monkeypatch.setattr(customer_orders, "for_peer", none)
    monkeypatch.setattr(peer_night, "night_for", empty)


class RegistryPool:
    """Exercise real is_opted_out normalization and owner-bound SQL, no DB writes."""
    def __init__(self, fail=None):
        self.fail = fail
        self.checked = []
        self.targets = {(OWNER, str(PEER))}

    async def execute(self, sql, *args):
        assert sql == coo._DDL and not args
        if self.fail == "schema":
            raise RuntimeError(MARKER)
        return "CREATE TABLE"

    async def fetchval(self, sql, *args):
        assert sql == "SELECT 1 FROM contact_opt_out WHERE owner_id=$1 AND target=$2"
        assert args[1] == str(PEER)
        self.checked.append(args)
        if self.fail == "read":
            raise RuntimeError(MARKER)
        return 1 if args in self.targets else None

    async def fetch(self, sql, *args):
        assert args[0] in (OWNER, OTHER) and args[1] == PEER
        return []


def test_proved_true_false_and_owner_scope_even_metadata_only():
    pool = RegistryPool()
    mine = asyncio.run(ui.get_thread(pool, OWNER, PEER))
    other = asyncio.run(ui.get_thread(pool, OTHER, PEER, sources=()))
    assert mine["opted_out"] is True and other["opted_out"] is False
    assert mine["messages"] == other["messages"] == []
    assert pool.checked == [(OWNER, str(PEER)), (OTHER, str(PEER))]


@pytest.mark.parametrize("fail", ["schema", "read"])
@pytest.mark.parametrize("sources", [None, ()])
def test_registry_unavailable_is_not_false_even_metadata_only(fail, sources, caplog):
    with pytest.raises(ui.ThreadReadUnavailable) as error:
        asyncio.run(ui.get_thread(RegistryPool(fail), OWNER, PEER, sources=sources))
    assert MARKER not in "".join(traceback.format_exception(error.value))
    assert MARKER not in caplog.text
    assert "реестр «не писать» не прочитан" in caplog.text
    assert not any(record.exc_info for record in caplog.records)


def test_non_boolean_registry_result_is_unknown(monkeypatch):
    async def invalid(*_a):
        return None

    monkeypatch.setattr(coo, "is_opted_out", invalid)
    with pytest.raises(ui.ThreadReadUnavailable):
        asyncio.run(ui.get_thread(RegistryPool(), OWNER, PEER))


def test_registered_route_returns_503_without_access_receipt(monkeypatch, caplog):
    from services import client_access_log, mini_app_api, mini_app_crm
    receipts = []

    async def audit(*_a, **kwargs):
        receipts.append(kwargs)
        return True

    monkeypatch.setattr(client_access_log, "record", audit)
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda _request: OWNER)

    async def run():
        app = web.Application()
        mini_app_crm.setup_routes(app, RegistryPool("read"))
        async with TestClient(TestServer(app)) as client:
            response = await client.get(f"/api/miniapp/inbox/{PEER}")
            payload = await response.json()
            assert receipts == []
            assert response.status == 503 and payload["code"] == "timeout"
            assert MARKER not in str(payload)

    asyncio.run(run())
    assert MARKER not in caplog.text
