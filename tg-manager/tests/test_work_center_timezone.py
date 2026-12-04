"""A WebView alias should reach the same owner-scoped queue as an IANA key."""
from unittest.mock import AsyncMock
import zoneinfo

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import pytest

from services import mini_app_api, mini_app_crm
from services.contacts_hub import workbench


@pytest.mark.asyncio
@pytest.mark.parametrize(("client_key", "system_key"), [
    ("Europe/Kiev", "Europe/Kyiv"),
    ("Europe/Kyiv", "Europe/Kiev"),
])
async def test_work_center_accepts_both_kyiv_spellings(monkeypatch, client_key, system_key):
    real_zone = zoneinfo.ZoneInfo("Europe/Kyiv")

    def single_spelling(key):
        if key != system_key:
            raise zoneinfo.ZoneInfoNotFoundError(key)
        return real_zone

    monkeypatch.setattr(zoneinfo, "ZoneInfo", single_spelling)
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda req: 301 if req.headers.get("X-Fixture-Owner") else None)
    queue = AsyncMock(return_value={"tasks": [], "bucket": "upcoming"})
    monkeypatch.setattr(workbench, "queue", queue)
    app = web.Application()
    mini_app_crm.setup_routes(app, None)
    headers = {"X-Fixture-Owner": "allowed"}
    path = "/api/miniapp/crm/workbench"
    async with TestClient(TestServer(app)) as client:
        response = await client.get(path, params={"tz": client_key, "bucket": "attention"}, headers=headers)
        assert response.status == 200
        assert (await response.json())["bucket"] == "upcoming"
        _, owner, zone, _, bucket, offset = queue.await_args.args
        assert (owner, zone, bucket, offset) == (301, real_zone, "attention", 0)
        bad_zone = await client.get(path, params={"tz": "Nepodderzhivaetsia/Zone"}, headers=headers)
        assert bad_zone.status == 400 and (await bad_zone.json())["code"] == "unknown_timezone"
        bad_bucket = await client.get(path, params={"bucket": "attention", "offset": "1"}, headers=headers)
        assert bad_bucket.status == 400
        unsigned = await client.get(path, params={"tz": client_key})
        assert unsigned.status == 401
        queue.assert_awaited_once()
