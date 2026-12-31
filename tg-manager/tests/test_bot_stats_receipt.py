"""Bot statistics report successful aggregates and actual date/count receipts."""
from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import date

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mini_app_api, mini_app_bots

UID = 73191
BOT = 73201
FIELDS = (
    "relay_sessions", "msg_in", "msg_out", "active_replies", "active_funnels",
    "funnel_users", "funnel_completed", "funnel_total_subs", "funnel_dropped",
    "relay_today", "aud_total", "aud_today", "aud_week", "broadcasts_total", "broadcasts_sent",
)


class _Pool:
    def __init__(self, *, owned=True, zero=False, daily=True, fail_at=None, daily_fail=False):
        self.owned, self.zero, self.daily = owned, zero, daily
        self.fail_at, self.daily_fail = fail_at, daily_fail
        self.calls = []
        self.ownership = []
        self.daily_calls = 0

    async def fetchval(self, sql, bot_id, uid):
        assert "FROM managed_bots" in sql and "added_by=$2" in sql and "deleted_at IS NULL" in sql
        self.ownership.append((bot_id, uid))
        return 1 if self.owned else None

    @asynccontextmanager
    async def acquire(self):
        yield _Conn(self)

    async def fetch(self, sql, bot_id, days):
        assert "FROM bot_users" in sql and "GROUP BY d" in sql
        assert (bot_id, days) == (BOT, "7")
        self.daily_calls += 1
        if self.daily_fail:
            raise RuntimeError("synthetic daily unavailable")
        return [{"d": date(2026, 12, 24), "cnt": 4}] if self.daily else []


class _Conn:
    def __init__(self, pool):
        self.pool = pool

    async def fetch(self, sql, bot_id):
        assert bot_id == BOT
        self.pool.calls.append(sql)
        n = len(self.pool.calls)
        if n == self.pool.fail_at:
            raise RuntimeError("synthetic aggregate unavailable")
        return [(0 if self.pool.zero else n,)]


async def _http(monkeypatch, pool, authenticated=True):
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda _: UID if authenticated else None)
    app = web.Application()
    mini_app_bots.setup_routes(app, pool)
    async with TestClient(TestServer(app)) as client:
        response = await client.get(f"/api/miniapp/bot/{BOT}/stats")
        try:
            data = await response.json()
        except Exception:
            data = {"error": await response.text()}
        return response.status, data


@pytest.mark.asyncio
async def test_nonempty_daily_growth_is_serialized_with_all_counters(monkeypatch):
    pool = _Pool()
    status, body = await _http(monkeypatch, pool)
    assert status == 200, body
    assert {key: body[key] for key in FIELDS} == dict(zip(FIELDS, range(1, 16)))
    assert body["daily_growth"] == [{"date": "2026-12-24", "count": 4}]
    assert pool.ownership == [(BOT, UID)] and len(pool.calls) == 15 and pool.daily_calls == 1


@pytest.mark.asyncio
async def test_successful_empty_report_distinct_from_failed_read(monkeypatch):
    status, body = await _http(monkeypatch, _Pool(zero=True, daily=False))
    assert status == 200 and body["daily_growth"] == []
    assert all(body[key] == 0 for key in FIELDS)


@pytest.mark.asyncio
@pytest.mark.parametrize("fail_at", [2, 8, 15])
async def test_failed_aggregate_is_not_reported_as_zero(monkeypatch, fail_at):
    pool = _Pool(daily=False, fail_at=fail_at)
    status, body = await _http(monkeypatch, pool)
    assert status >= 400 and "error" in body
    assert not set(FIELDS).intersection(body)
    assert len(pool.calls) == fail_at and pool.daily_calls == 0


@pytest.mark.asyncio
async def test_failed_daily_read_is_not_reported_as_empty_chart(monkeypatch):
    status, body = await _http(monkeypatch, _Pool(daily_fail=True))
    assert status >= 400 and "error" in body and "daily_growth" not in body


@pytest.mark.asyncio
@pytest.mark.parametrize(("owned", "authenticated", "expected"), [(False, True, 404), (True, False, 401)])
async def test_account_authority_checked_before_statistics(monkeypatch, owned, authenticated, expected):
    pool = _Pool(owned=owned)
    status, body = await _http(monkeypatch, pool, authenticated)
    assert status == expected and "error" in body
    assert not pool.calls and pool.daily_calls == 0


@pytest.mark.asyncio
async def test_exact_api_receipts_reach_mobile_statistics_screen(monkeypatch, tmp_path):
    import json
    import os
    from pathlib import Path
    import shutil
    import subprocess
    import sys

    if not shutil.which("node") or not os.getenv("CHROME_BIN"):
        pytest.skip("requires local Chromium")
    good_status, good = await _http(monkeypatch, _Pool())
    failed_status, failed = await _http(monkeypatch, _Pool(daily=False, fail_at=8))
    assert good_status == 200 and failed_status >= 400
    receipts = tmp_path / "bot-stats-receipts.json"
    receipts.write_text(json.dumps({"good": {"status": good_status, "data": good},
                                    "failed": {"status": failed_status, "data": failed}}), encoding="utf-8")
    result = subprocess.run(
        ["node", "--test", "--test-name-pattern=actual receipt",
         "deploy/scripts/check_bot_stats_scope_dom.mjs"],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "PYTHON": sys.executable, "BOT_STATS_RECEIPT_FILE": str(receipts)},
        capture_output=True, text=True, timeout=100, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
