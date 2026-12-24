"""The owner's read-only session list must not turn incomplete evidence into clearance."""
from types import SimpleNamespace
import json

import pytest
from aiohttp.test_utils import make_mocked_request
from services import profile_setter_engine as pse
from services import account_manager as am
from tests.test_session_hash_survives_the_browser import _app, _handler


def item(h, current=False):
    return SimpleNamespace(hash=h, current=current, date_created=1_600_000_000, date_active=1_600_000_000)


@pytest.mark.asyncio
@pytest.mark.parametrize("items,valid", [
    ([], False), ([item(11)], False), ([item(0, True), item(0, True)], False),
    ([item(0, True), item(0)], False), ([item(0, True), item("bad")], False),
    ([item(0, True), item(11), item(11)], False),
    ([item(0, True)], True), ([item(0, True), item(-11)], True),
])
async def test_owner_read_requires_complete_snapshot(monkeypatch, items, valid):
    class Client:
        async def __call__(self, _request):
            return SimpleNamespace(authorizations=items)
    client = Client()
    async def connect(*_args):
        return client
    async def disconnect(_client):
        assert _client is client
    monkeypatch.setattr(pse, "_connect", connect)
    monkeypatch.setattr(pse, "_safe_disconnect", disconnect)
    before = await am.authorizations_snapshot(client)
    result = await pse.list_sessions("synthetic fixture", {})
    assert result["ok"] is valid
    if valid:
        assert result["sessions"] == before[0]
    else:
        assert "sessions" not in result
    # Other callers still get their existing default snapshot representation.
    assert await am.authorizations_snapshot(client) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("res", [{"ok": True}, {"ok": True, "sessions": None}, {"ok": True, "sessions": ""}])
async def test_owner_read_rejects_missing_list(monkeypatch, res):
    app = _app(monkeypatch)
    # _app sets up a synthetic auth owner and account row, then the producer.
    async def producer(*_args):
        return res
    monkeypatch.setattr(pse, "list_sessions", producer)
    request = make_mocked_request("GET", "/api/miniapp/account/5/sessions", match_info={"acc_id":"5"})
    response = await _handler(app, "/api/miniapp/account/{acc_id}/sessions")(request)
    assert response.status >= 400
    assert json.loads(response.text).get("ok") is not True
