"""Synthetic list read failures are not confirmed empty Inbox results."""
import pytest
from services import unified_inbox as ui


class Pool:
    def __init__(self, fail=None):
        self.fail = fail

    async def fetch(self, query, *args):
        assert args[0] == 42
        if self.fail and self.fail in query:
            raise OSError("synthetic unavailable source")
        return []


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["FROM inbox_messages", "FROM vault_messages",
                                     "FROM bot_sales_dialogs", "FROM relay_sessions"])
async def test_list_source_failure_is_not_empty(source):
    with pytest.raises(RuntimeError):
        await ui.list_threads(Pool(source), 42)


@pytest.mark.asyncio
async def test_confirmed_empty_list():
    assert await ui.list_threads(Pool(), 42) == {
        "threads": [], "total": 0, "waiting": 0, "unread": 0,
    }


@pytest.mark.asyncio
async def test_malformed_read_is_not_empty():
    class Malformed(Pool):
        async def fetch(self, query, *args):
            return None
    with pytest.raises(RuntimeError):
        await ui.list_threads(Malformed(), 42)


@pytest.mark.asyncio
async def test_signed_route_reports_unavailable_then_confirmed_empty(monkeypatch, caplog):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from services import mini_app_api, mini_app_crm
    from services.mini_app_auth import make_token

    secret = "100000:synthetic-inbox-fixture"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: secret)
    pool = Pool("FROM relay_sessions")
    app = web.Application()
    mini_app_crm.setup_routes(app, pool)
    headers = {"Authorization": "Bearer " + make_token(42, secret, sid="inbox-fixture")}
    async with TestClient(TestServer(app)) as client:
        path = "/api/miniapp/inbox"
        assert (await client.get(path)).status == 401
        response = await client.get(path, headers=headers)
        assert response.status == 503
        body = await response.json()
        assert "threads" not in body and "total" not in body
        assert "synthetic unavailable" not in str(body)
        assert "inbox_list: unavailable" in caplog.text
        assert "synthetic unavailable source" not in caplog.text
        pool.fail = None
        response = await client.get(path, headers=headers)
        assert response.status == 200
        assert (await response.json())["total"] == 0
