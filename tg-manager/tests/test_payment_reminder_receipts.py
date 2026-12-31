"""A payment reminder is non-idempotent: unknown transport outcomes never retry."""
from __future__ import annotations

import ast
import asyncio
import logging
import os
import uuid
from pathlib import Path
import importlib
import sys
from types import ModuleType

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import sales_orders as so, mini_app_sales

ROOT = Path(__file__).resolve().parents[1]
_OWNER = 701
_ORDER = {"id": 901, "owner_id": _OWNER, "bot_id": 42, "customer_chat_id": 999}
_BULK = "/api/miniapp/sales/orders/payment_reminders"
_SINGLE = "/api/miniapp/sales/order/901/payment_reminder"


def _module(monkeypatch, name, **attrs):
    mod = ModuleType(name)
    mod.__dict__.update(attrs)
    monkeypatch.setitem(sys.modules, name, mod)
    parent, _, child = name.rpartition(".")
    if parent:
        monkeypatch.setattr(importlib.import_module(parent), child, mod, raising=False)
    return mod


def _dedup_function(name="notify_dedup_ok"):
    path = ROOT / "database" / "db.py"
    tree = ast.parse(path.read_text("utf-8"))
    func = next(x for x in tree.body if isinstance(x, ast.AsyncFunctionDef) and x.name == name)
    scope = {"log": logging.getLogger(__name__)}
    exec(compile(ast.Module(body=[func], type_ignores=[]), str(path), "exec"), scope)
    return scope[name]


@pytest.mark.asyncio
async def test_strict_claim_fails_closed_and_legacy_notices_unchanged():
    claim = _dedup_function()
    class LostPool:
        async def fetchrow(self, *_args):
            raise RuntimeError("synthetic commit outcome unknown")
    assert await claim(LostPool(), _OWNER, "legacy", 10) is True
    with pytest.raises(RuntimeError):
        await claim(LostPool(), _OWNER, "pay_remind:901", 10, fail_closed=True)
    peek = _dedup_function("notify_dedup_peek")
    assert await peek(LostPool(), _OWNER, "legacy", 10) is True
    with pytest.raises(RuntimeError):
        await peek(LostPool(), _OWNER, "pay_remind:901", 10, fail_closed=True)


@pytest.fixture
def actual_delivery(monkeypatch):
    # Actual _call implementation, but a fake transport that cannot make HTTP.
    if "config" not in sys.modules:
        try:
            importlib.import_module("config")
        except ModuleNotFoundError:
            _module(monkeypatch, "config", MAX_CONCURRENT=3)
    from services import bot_api
    monkeypatch.setattr(bot_api, "api_url", lambda *_a: "http://synthetic.invalid/never")
    monkeypatch.setattr(bot_api, "_semaphore", None)
    async def no_sleep(*_a):
        return None
    monkeypatch.setattr(bot_api.asyncio, "sleep", no_sleep)
    _module(monkeypatch, "services.sales_points", token_of=lambda *_a: "fixture-token")
    monkeypatch.setattr(so, "payment_reminder_text", lambda _o: "synthetic-only")
    class Pool:
        async def fetchval(self, *_args):
            return "fixture-token"
        async def fetchrow(self, *_args):
            return None
    class Session:
        def __init__(self, outcome):
            self.calls = []
            self.outcome = outcome
        def post(self, *_args, **kwargs):
            self.calls.append(kwargs)
            return self
        async def __aenter__(self):
            if self.outcome == "lost":
                raise asyncio.TimeoutError()
            return self
        async def __aexit__(self, *_args):
            return False
        @property
        def status(self):
            return 200 if self.outcome == "ok" else 429 if self.outcome == "deferred" else 403
        async def json(self):
            return ({"ok": True} if self.outcome == "ok" else
                    {"ok": False, "error_code": 429, "parameters": {"retry_after": 60}}
                    if self.outcome == "deferred" else {"ok": False, "error_code": 403})
    return Pool(), Session


@pytest.mark.asyncio
async def test_lost_transport_is_one_attempt_and_unknown(actual_delivery):
    pool, Session = actual_delivery
    http = Session("lost")
    try:
        await so.remind_payment(pool, http, _ORDER)
    except Exception as exc:
        assert type(exc).__name__ == "PaymentReminderUncertain"
    else:
        pytest.fail(f"lost transport was not classified as unknown: {len(http.calls)} attempts")
    assert len(http.calls) == 1 and http.calls[0]["allow_redirects"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome,expected", [("ok", True), ("rejected", False)])
async def test_confirmed_receipts_still_distinguished(actual_delivery, outcome, expected):
    pool, Session = actual_delivery
    http = Session(outcome)
    assert await so.remind_payment(pool, http, _ORDER) is expected
    assert len(http.calls) == 1


@pytest.fixture
async def reminder_client(monkeypatch):
    calls = {"claim": 0, "forget": 0, "send": 0}
    state = {"peek_error": False, "claim_error": False, "outcome": "unknown", "claimed": False,
             "claimed_keys": set(), "rows": [_ORDER], "outcomes": {}}
    class Pool:
        async def fetch(self, query, owner, _limit):
            assert "o.owner_id = $1" in query and owner == _OWNER
            return state["rows"]
    pool = Pool()
    async def peek(_pool, _owner, key, _seconds, *, fail_closed=False):
        if state["peek_error"]:
            if fail_closed:
                raise RuntimeError("synthetic preview storage unavailable")
            return True
        return key in state["claimed_keys"]
    async def claim(_pool, _owner, key, _seconds, *, fail_closed=False):
        calls["claim"] += 1
        if state["claim_error"]:
            if fail_closed:
                raise RuntimeError("synthetic storage unavailable")
            return True
        if key in state["claimed_keys"]:
            return False
        state["claimed_keys"].add(key)
        state["claimed"] = True
        return True
    async def forget(_pool, _owner, key):
        calls["forget"] += 1
        state["claimed_keys"].discard(key)
        state["claimed"] = bool(state["claimed_keys"])
    async def send(_pool, _http, order):
        calls["send"] += 1
        outcome = state["outcomes"].get(order["id"], state["outcome"])
        if outcome == "unknown":
            raise RuntimeError("synthetic lost delivery receipt")
        if outcome == "deferred":
            raise getattr(so, "PaymentReminderDeferred", RuntimeError)("synthetic platform pause")
        return outcome == "ok"
    try:
        importlib.import_module("database")
    except ModuleNotFoundError:
        _module(monkeypatch, "database", __path__=[])
    _module(monkeypatch, "database.db", notify_dedup_peek=peek,
            notify_dedup_ok=claim, notify_dedup_forget=forget)
    monkeypatch.setattr(so, "payment_reminder_text", lambda _: "synthetic-only")
    monkeypatch.setattr(so, "remind_payment", send)
    for name in ("bot_sales_persona", "provider_marketplace", "ai_gateway", "ai_quality"):
        _module(monkeypatch, f"services.{name}")
    _module(monkeypatch, "services.owner_reason",
            response=lambda _exc, **_kw: web.json_response({"error": "synthetic"}, status=502))
    for name in ("mini_app_sales_setup", "mini_app_shop_network", "mini_app_sales_home",
                 "mini_app_sales_network", "mini_app_sales_targets", "deal_mediator_http"):
        _module(monkeypatch, f"services.{name}", setup_routes=lambda *_: None)
    _module(monkeypatch, "services.security", validate_string=lambda x, *_a, **_kw: x)
    async def owner_row(_pool, query, order, owner):
        assert "owner_id=$2" in query and order == 901 and owner == _OWNER
        return _ORDER
    _module(monkeypatch, "services.mini_app_api",
            _err=lambda msg, status=400: web.json_response({"error": msg}, status=status),
            _get_uid=lambda req: _OWNER if req.headers.get("X-Synthetic-Owner") == "yes" else None,
            _is_admin=lambda _: False, _json_resp=web.json_response,
            _list_limit=None, _list_offset=None, _owner_ru=lambda msg: msg,
            _safe_fetchrow=owner_row,
            int_field=None, log=logging.getLogger(__name__))
    class NoNetwork:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *_args):
            return False
    app = web.Application()
    mini_app_sales.setup_routes(app, pool)
    async with TestClient(TestServer(app)) as client:
        monkeypatch.setattr(aiohttp, "ClientSession", NoNetwork)
        yield client, calls, state


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [_SINGLE, _BULK])
async def test_unconfirmed_receipt_keeps_claim_and_prevents_replay(reminder_client, path):
    client, calls, state = reminder_client
    headers = {"X-Synthetic-Owner": "yes"}
    first = await client.post(path, headers=headers, json={})
    assert first.status == 409
    assert state["claimed"] and calls["forget"] == 0 and calls["send"] == 1
    await client.post(path, headers=headers, json={})
    assert calls["send"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [_SINGLE, _BULK])
async def test_claim_storage_error_blocks_delivery(reminder_client, path):
    client, calls, state = reminder_client
    state["claim_error"] = True
    state["outcome"] = "ok"
    res = await client.post(path, headers={"X-Synthetic-Owner": "yes"}, json={})
    assert res.status == 503 and calls["send"] == 0 and calls["forget"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [_SINGLE, _BULK])
async def test_explicit_rejection_can_release_existing_mark(reminder_client, path):
    client, calls, state = reminder_client
    state["outcome"] = "rejected"
    await client.post(path, headers={"X-Synthetic-Owner": "yes"}, json={})
    assert calls["send"] == 1 and calls["forget"] == 1 and not state["claimed"]



@pytest.mark.asyncio
async def test_confirmed_platform_pause_is_not_retried(actual_delivery):
    pool, Session = actual_delivery
    http = Session("deferred")
    try:
        await so.remind_payment(pool, http, _ORDER)
    except Exception as exc:
        assert type(exc).__name__ == "PaymentReminderDeferred"
    else:
        pytest.fail(f"platform pause was not classified: {len(http.calls)} attempts")
    assert len(http.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [_SINGLE, _BULK])
async def test_platform_pause_retains_claim(reminder_client, path):
    client, calls, state = reminder_client
    state["outcome"] = "deferred"
    res = await client.post(path, headers={"X-Synthetic-Owner": "yes"}, json={})
    assert res.status == 429 and state["claimed"] and calls["forget"] == 0


@pytest.mark.asyncio
async def test_actual_postgres_claim_is_atomic_and_owner_scoped():
    dsn = os.getenv("INFRAGRAM_TEST_DSN")
    if not dsn:
        pytest.skip("isolated PostgreSQL test DSN not configured")
    import asyncpg
    schema = "receipt_" + uuid.uuid4().hex
    root = await asyncpg.connect(dsn)
    try:
        await root.execute(f'CREATE SCHEMA "{schema}"')
        await root.execute(f'CREATE TABLE "{schema}".notification_dedup ('
                           'user_id bigint NOT NULL, dedup_key text NOT NULL, '
                           'last_sent timestamptz NOT NULL, PRIMARY KEY(user_id, dedup_key))')
        async with asyncpg.create_pool(dsn, min_size=2, max_size=2,
                                       server_settings={"search_path": schema}) as pool:
            claim = _dedup_function()
            results = await asyncio.gather(
                claim(pool, _OWNER, "pay_remind:901", 86400, fail_closed=True),
                claim(pool, _OWNER, "pay_remind:901", 86400, fail_closed=True))
            assert sorted(results) == [False, True]
            assert await claim(pool, _OWNER + 1, "pay_remind:901", 86400, fail_closed=True)
            assert await pool.fetchval("SELECT count(*) FROM notification_dedup") == 2
    finally:
        await root.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        await root.close()



@pytest.mark.asyncio
async def test_bulk_stops_after_unknown_and_reports_confirmed_partial(reminder_client):
    client, calls, state = reminder_client
    state["rows"] = [_ORDER, {**_ORDER, "id": 902}, {**_ORDER, "id": 903}]
    state["outcomes"] = {901: "ok", 902: "unknown", 903: "ok"}
    response = await client.post(_BULK, headers={"X-Synthetic-Owner": "yes"}, json={})
    assert response.status == 409
    error = (await response.json())["error"]
    assert "Подтверждено отправок: 1" in error and "Остальные не начинали: 1" in error
    assert calls["send"] == 2 and calls["forget"] == 0
    assert state["claimed_keys"] == {"pay_remind:901", "pay_remind:902"}



@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["GET", "HEAD", "POST"])
async def test_unavailable_preview_is_not_reported_as_recent(reminder_client, method):
    client, calls, state = reminder_client
    state["peek_error"] = True
    res = await client.request(method, _BULK, headers={"X-Synthetic-Owner": "yes"})
    assert res.status == 503 and not any(calls.values())



@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["unknown", "deferred"])
async def test_retained_marker_is_protection_not_success_receipt(reminder_client, outcome):
    client, calls, state = reminder_client
    state["outcome"] = outcome
    headers = {"X-Synthetic-Owner": "yes"}
    first = await client.post(_BULK, headers=headers, json={})
    assert first.status == (409 if outcome == "unknown" else 429)
    preview = await client.get(_BULK, headers=headers)
    data = await preview.json()
    assert data["protected_today"] == data["reminded_today"] == 1
    assert data["will_send"] == 0
    again = await client.post(_BULK, headers=headers, json={})
    assert again.status == 409
    error = (await again.json())["error"]
    assert "защита от повтора" in error and "уже напоминали" not in error
    assert calls["send"] == 1 and calls["forget"] == 0


def test_bulk_ui_does_not_turn_claim_into_receipt():
    import json
    import shutil
    import subprocess
    node = shutil.which("node")
    assert node, "Node is required to verify the actual client wording"
    js = (ROOT / "mini_app/screens/sales_manager.js").read_text("utf-8")
    start = js.index("async function spRemindAllUnpaid()")
    end = js.index("async function spExportOrdersCsv()", start)
    src = js[start:end]
    probe = r"""
const lines=[], calls=[];
let data, approved=false, fail=false;
const num = n => String(n);
const plural = (n,a,b,c) => n===1?a:n<5?b:c;
const toast = s => lines.push(s);
const errRu = (e,fallback) => fallback;
const askConfirm = async s => {lines.push(s); return approved};
const spOrders = () => {};
const api = async (path, opts) => {
  calls.push(opts?.method || 'GET');
  if (opts?.method === 'POST') {
    if (fail) throw Error('lost');
    return {sent:1,failed:0,left:0};
  }
  return data;
};
"""
    probe += src + r"""
(async()=>{
  data={protected_today:1,reminded_today:1,will_send:0}; await spRemindAllUnpaid();
  data={protected_today:1,reminded_today:1,will_send:2}; await spRemindAllUnpaid();
  data={reminded_today:1,will_send:2}; await spRemindAllUnpaid();
  approved=true; data={protected_today:0,will_send:1}; await spRemindAllUnpaid();
  fail=true; await spRemindAllUnpaid();
  console.log(JSON.stringify({lines,calls}));
})().catch(e=>{console.error(e);process.exit(1)});
"""
    result = subprocess.run([node, "-e", probe], text=True, capture_output=True, timeout=20)
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert out["calls"] == ["GET", "GET", "GET", "GET", "POST", "GET", "POST"]
    assert all("защита от повтора" in text.lower() for text in out["lines"][:3]), out
    assert all("уже напоминали" not in text.lower() for text in out["lines"])
    assert any("Отправка подтверждена: 1" in text for text in out["lines"])
    assert "Результат не подтверждён" in out["lines"][-1]
