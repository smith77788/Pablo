"""Failure and recovery on one real, authenticated HTTP event stream."""
import asyncio
import json
import os
from pathlib import Path
import shutil
import subprocess

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
import pytest

from services import mini_app_api as api
from services.mini_app_auth import make_url_ticket


@pytest.mark.asyncio
@pytest.mark.parametrize("initial_failure", [False, True])
async def test_progress_snapshot_recovers_on_same_stream(monkeypatch, initial_failure):
    owner = 5302411
    secret = "fixture-signing-secret-live-progress-2026"
    path = "/api/miniapp/events"
    sample = dict(id=12, op_type="fixture", label="Fixture", total_items=7,
                  done_items=3, status="running")
    sequence = [None, None, [sample], [sample], None, []]
    if not initial_failure:
        sequence.insert(0, [sample])

    class Fixture:
        calls = 0

        async def fetchval(self, sql, *args):
            return None  # no platform ban

        async def fetch(self, sql, *args):
            if "status='running'" not in sql:
                return []
            assert args == (owner,)
            i = min(self.calls, len(sequence) - 1)
            self.calls += 1
            snapshot = sequence[i]
            if snapshot is None:
                raise OSError("fixture: operation queue unavailable")
            return snapshot

    async def stats(*args):
        return {}

    monkeypatch.setattr(api, "_bot_token", lambda: secret)
    monkeypatch.setattr(api, "_stats", stats)
    monkeypatch.setattr(api, "SSE_TICK_SECONDS", 0.02)
    pool = Fixture()
    app = web.Application()
    api.setup_routes(app, pool)
    app.on_startup.clear()  # No migrations/backfills on the queue-read fixture.
    observed, current = [], []
    async with TestClient(TestServer(app)) as client:
        ticket = make_url_ticket(owner, secret, path, sid="fixture-sse-session")
        async with client.get(path, params={"ticket": ticket}) as resp:
            assert resp.status == 200
            async with asyncio.timeout(3):
                async for line in resp.content:
                    assert line not in (b"event: op_complete\n", b"event: auth_expired\n")
                    if line == b"event: op_progress\n":
                        current.append(json.loads((await resp.content.readline())[6:]))
                    elif line == b"event: op_progress_unavailable\n":
                        assert json.loads((await resp.content.readline())[6:]) == {}
                        current.append("unavailable")
                    elif line.startswith(b": keepalive"):
                        observed.append(current)
                        current = []
                        if len(observed) == len(sequence) - 1:
                            break

    healthy = {"items": [dict(id=12, op_type="fixture", label="Fixture",
                             total=7, done=3, pct=42, status="running")]}
    expected = [[healthy], [], ["unavailable"], [{"items": []}]]
    if initial_failure:
        assert observed == [["unavailable"], *expected]
    else:
        assert observed == [[healthy, "unavailable"], [], *expected]
    assert pool.calls == len(sequence), "no extra DB round trip outside each normal SSE tick"

def test_live_progress_outage_in_chromium():
    if not shutil.which("node") or not all(
        Path(os.getenv(k, "")).is_file() for k in ("PLAYWRIGHT_JS", "CHROME_BIN")
    ):
        pytest.skip("requires Node.js, PLAYWRIGHT_JS and CHROME_BIN")
    script = Path(__file__).parent / "js" / "op_progress_unavailable_browser.mjs"
    subprocess.run(["node", str(script)], check=True, timeout=20)
