"""The detail card must not infer a terminal receipt's end from today's clock."""
from datetime import UTC, datetime, timedelta

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_api, mini_app_operations
from services.mini_app_auth import make_token


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "start_delta", "end_delta", "expected"), [
    ("done", -60, None, None),
    ("partial", -60, None, None),
    ("failed", -60, None, None),
    ("done", -60, -30, 30),
    ("partial", -60, -30, 30),
    ("failed", -60, -30, 30),
    ("done", -30, -60, None),
    ("partial", -30, 3600, None),
    ("failed", None, -30, None),
    ("done", -30, -30, 0),
    ("running", -60, None, "running"),
    ("running", 3600, None, None),
    ("running", -60, -30, None),
    ("pending", -60, None, None),
    ("paused", -60, None, None),
    ("scheduled", -60, -30, None),
    ("waiting_approval", -60, None, None),
    ("cancelled", -60, -30, None),
    ("unrecognized", -60, None, None),
])
async def test_owned_detail_reports_only_known_duration(
    monkeypatch, status, start_delta, end_delta, expected,
):
    owner, op_id = 19, 88
    key = "operation-duration-local-unsigned-secret-fixture"
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: key)
    now = datetime.now(UTC).replace(microsecond=0)
    start = None if start_delta is None else now + timedelta(seconds=start_delta)
    end = None if end_delta is None else now + timedelta(seconds=end_delta)

    class FixturePool:
        async def fetchrow(self, sql, *args):
            assert sql.endswith(" WHERE q.id=$1 AND q.owner_id=$2")
            assert args == (op_id, owner)
            return {
                "id": op_id, "op_type": "fixture", "status": status,
                "lifecycle": status, "started_at": start, "finished_at": end,
                "counts": None, "event_id": None,
            }

        async def fetch(self, *args):
            return []

    app = web.Application()
    mini_app_operations.setup_routes(app, FixturePool())
    headers = {"Authorization": "Bearer " + make_token(owner, key)}
    async with TestClient(TestServer(app)) as client:
        async with client.get(f"/api/miniapp/operation/{op_id}", headers=headers) as response:
            assert response.status == 200
            body = await response.json()
    assert body["status"] == status
    assert body["started_at"] == (start.isoformat() if start else None)
    assert body["finished_at"] == (end.isoformat() if end else None)
    if expected is None:
        assert "duration_s" not in body
    elif expected == "running":
        lower = 60
        upper = int((datetime.now(UTC) - start).total_seconds())
        assert lower <= body["duration_s"] <= upper
    else:
        assert body["duration_s"] == expected
