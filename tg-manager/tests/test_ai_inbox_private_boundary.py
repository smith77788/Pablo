"""Private Inbox: real signed HTTP and gateway seams, synthetic data only."""
import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from services import ai_gateway, crm_promises, owner_sessions
from services import ai_inbox_assist as ia
from services import bot_sales_persona as sp
from services import mini_app_api as api
from services import unified_inbox as ui
from services.mini_app_auth import make_token

OWNER = 71008301
PEER = 81008301
SIGN = "fixture-inbox-signature"
SID = "fixture-inbox-session"
MARKER = "SYNTHETIC_INBOX_DIAGNOSTIC"
SAMPLES = [
    "Сколько стоит? Bearer SYNTHETIC_INBOX_ONLY_CREDENTIAL_123456 fixture@example.invalid",
    "Сколько стоит? у моего вымышленного знакомого редкая болезнь",
    "Сколько стоит?",
]


@pytest.fixture
def no_egress(monkeypatch):
    attempts = []
    async def attempt(*args, **kwargs):
        attempts.append((args, kwargs))
        return False
    monkeypatch.setattr(ai_gateway, "_try_claude", attempt)
    monkeypatch.setattr(ai_gateway, "_try_openai_compatible", attempt)
    monkeypatch.setattr(ai_gateway, "check_limit", AsyncMock(return_value=(True, {})))
    monkeypatch.setattr(ai_gateway, "_record", AsyncMock())
    # Real wrappers keep the baseline route capable of reaching the mocked
    # provider seams; the privacy boundary must stop even gateway entry.
    monkeypatch.setattr(ai_gateway, "chat", AsyncMock(wraps=ai_gateway.chat))
    monkeypatch.setattr(ai_gateway, "complete", AsyncMock(wraps=ai_gateway.complete))
    yield attempts
    assert not attempts
    ai_gateway.chat.assert_not_called()
    ai_gateway.complete.assert_not_called()
    ai_gateway.check_limit.assert_not_called()
    ai_gateway._record.assert_not_called()


@pytest.mark.parametrize("text", SAMPLES)
def test_all_local_helpers_never_send_mixed_data(no_egress, text):
    msgs = [{"direction": "in", "text": text}]

    async def scenario():
        return (await ia.classify(msgs, owner_id=OWNER),
                await ia.draft_reply(msgs, owner_id=OWNER, business=MARKER,
                                     persona=MARKER, strategy=MARKER),
                await ia.summarize(msgs, owner_id=OWNER))

    intent, draft, summary = asyncio.run(scenario())
    assert intent == {"intent": "price", "label": "Спрашивает цену", "by": "rules"}
    assert draft["by"] == summary["by"] == "rules"
    assert draft["privacy_blocked"] is summary["privacy_blocked"] is True
    assert "уточню" in draft["draft"].lower()
    assert "Сколько стоит?" in summary["summary"]
    assert "provider" not in draft and "model" not in draft
    assert "локально" in draft["reason"] and MARKER not in draft["draft"]


@pytest.mark.parametrize("messages", [None, {"text": MARKER}, [MARKER],
                                     [{"direction": "in", "text": {"secret": MARKER}}]])
def test_malformed_messages_do_not_make_up_receipt(no_egress, messages):
    for func in (ia.classify, ia.draft_reply, ia.summarize):
        with pytest.raises(ValueError):
            asyncio.run(func(messages, owner_id=OWNER))


class Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append(record)


def test_signed_routes_keep_local_owner_knowledge_and_no_egress(no_egress, monkeypatch):
    calls = []
    async def thread(pool, uid, peer, limit):
        calls.append((uid, peer, limit))
        return {"messages": [{"direction": "in", "text": SAMPLES[0] + " доставка",
                              "account_id": 9, "bot_id": 7}], "contact_id": MARKER}
    monkeypatch.setattr(ui, "get_thread", thread)
    monkeypatch.setattr(api, "_bot_token", lambda: SIGN)
    monkeypatch.setattr(owner_sessions, "_REVOKED", set())
    # A private mixed thread must never load persona memory merely for rules.
    monkeypatch.setattr(ia, "_reply_context", AsyncMock(side_effect=AssertionError(MARKER)))
    monkeypatch.setattr(crm_promises, "owner_tz", AsyncMock(return_value=None))
    persona = {"id": 7, "bot_id": 7, "currency": "UAH"}
    pool = SimpleNamespace(fetch=AsyncMock(return_value=[persona]))
    monkeypatch.setattr(sp, "list_personas", AsyncMock(side_effect=AssertionError("wide query")))
    monkeypatch.setattr(sp, "list_faq", AsyncMock(return_value=[
        {"question": "Условия доставки", "keywords": "доставка", "answer": "Цена уточняется."}]))
    monkeypatch.setattr(sp, "list_products", AsyncMock(return_value=[]))

    async def scenario():
        app = web.Application()
        ia.setup_routes(app, pool)
        auth = {"Authorization": "Bearer " + make_token(OWNER, SIGN, sid=SID)}
        async with TestClient(TestServer(app)) as client:
            for action in ("ai-draft", "ai-summary"):
                path = f"/api/miniapp/inbox/{PEER}/{action}"
                denied = await client.post(path)
                assert denied.status == 401
                r = await client.post(path, headers=auth)
                assert r.status == 200
                body = await r.json()
                assert body["by"] == "rules" and body["privacy_blocked"] is True
                assert body["intent"]["intent"] == "price"
                assert "provider" not in body and "persona" not in body and "model" not in body
                if action == "ai-draft":
                    assert body["draft"] == "Цена уточняется."
                else:
                    assert "Сколько стоит?" in body["summary"]

    asyncio.run(scenario())
    assert calls == [(OWNER, PEER, 200)] * 2
    sp.list_personas.assert_not_awaited()
    pool.fetch.assert_awaited_once_with(
        "SELECT id, bot_id, currency FROM bot_sales_personas "
        "WHERE owner_id=$1 ORDER BY created_at DESC", OWNER)
    sp.list_faq.assert_awaited_once_with(pool, 7, active_only=True)
    sp.list_products.assert_awaited_once_with(pool, 7, active_only=True)
    ia._reply_context.assert_not_awaited()


def test_signed_failures_never_log_raw_private_diagnostics(monkeypatch, no_egress):
    monkeypatch.setattr(api, "_bot_token", lambda: SIGN)
    monkeypatch.setattr(owner_sessions, "_REVOKED", set())
    monkeypatch.setattr(ui, "get_thread", AsyncMock(side_effect=ConnectionError(MARKER)))
    capture = Capture()
    api.log.addHandler(capture)
    try:
        async def scenario():
            app = web.Application()
            ia.setup_routes(app, object())
            auth = {"Authorization": "Bearer " + make_token(OWNER, SIGN, sid=SID)}
            async with TestClient(TestServer(app)) as client:
                for action in ("ai-draft", "ai-summary"):
                    r = await client.post(f"/api/miniapp/inbox/{PEER}/{action}", headers=auth)
                    assert r.status == 503
                    assert MARKER not in repr(await r.json())
        asyncio.run(scenario())
    finally:
        api.log.removeHandler(capture)
    assert len(capture.records) == 2
    for record in capture.records:
        assert not record.exc_info
        assert MARKER not in record.getMessage() and str(OWNER) not in record.getMessage()


def test_knowledge_failure_no_raw_owner_or_trace(monkeypatch, no_egress):
    pool = SimpleNamespace(fetch=AsyncMock(side_effect=RuntimeError(MARKER)))
    capture = Capture()
    ia.log.addHandler(capture)
    try:
        assert asyncio.run(ia.load_knowledge(pool, OWNER, [])) == {}
    finally:
        ia.log.removeHandler(capture)
    assert len(capture.records) == 1
    assert not capture.records[0].exc_info
    assert MARKER not in capture.records[0].getMessage()
    assert str(OWNER) not in capture.records[0].getMessage()


def test_empty_incoming_route_does_not_read_knowledge(no_egress, monkeypatch):
    monkeypatch.setattr(api, "_bot_token", lambda: SIGN)
    monkeypatch.setattr(owner_sessions, "_REVOKED", set())
    monkeypatch.setattr(ui, "get_thread", AsyncMock(return_value={
        "messages": [{"direction": "out", "text": "Привет"},
                     {"direction": "in", "text": "  "}]}))
    monkeypatch.setattr(ia, "load_knowledge", AsyncMock(side_effect=AssertionError("no inquiry")))
    pool = SimpleNamespace(fetch=AsyncMock(side_effect=AssertionError("no catalog")))
    async def scenario():
        app = web.Application()
        ia.setup_routes(app, pool)
        auth = {"Authorization": "Bearer " + make_token(OWNER, SIGN, sid=SID)}
        async with TestClient(TestServer(app)) as client:
            r = await client.post(f"/api/miniapp/inbox/{PEER}/ai-draft", headers=auth)
            assert r.status == 200
            body = await r.json()
            assert body["draft"] is None
            assert body["reason"] == "В разговоре нет сообщения клиента, на которое отвечать"
            assert body["intent"] == {"intent": "other", "label": "Другое", "by": "rules"}
    asyncio.run(scenario())
    ia.load_knowledge.assert_not_awaited()
    pool.fetch.assert_not_awaited()


@pytest.mark.parametrize("rows,bots,expected_id,currency", [
    ([{"id": 1, "bot_id": 7, "currency": " uah "}], [], 1, "UAH"),
    ([{"id": 1, "bot_id": 7, "currency": "UAH"},
      {"id": 2, "bot_id": 8, "currency": " eur "}], [8], 2, "EUR"),
    ([{"id": 1, "bot_id": 7, "currency": None}], [99], 1, "USD"),
    ([{"id": 1, "bot_id": 7, "currency": "UAH"},
      {"id": 2, "bot_id": 8, "currency": "USD"}], [7, 8], None, None),
    ([{"id": 1, "bot_id": 7, "currency": "UAH"},
      {"id": 2, "bot_id": 8, "currency": "USD"}], [99], None, None),
])
def test_catalog_projection_preserves_existing_owner_matching(no_egress, monkeypatch,
                                                              rows, bots, expected_id, currency):
    pool = SimpleNamespace(fetch=AsyncMock(return_value=rows))
    monkeypatch.setattr(sp, "list_personas", AsyncMock(side_effect=AssertionError("wide query")))
    monkeypatch.setattr(sp, "list_faq", AsyncMock(return_value=[]))
    monkeypatch.setattr(sp, "list_products", AsyncMock(return_value=[]))
    result = asyncio.run(ia.load_knowledge(pool, OWNER, [{"bot_id": b} for b in bots]))
    pool.fetch.assert_awaited_once_with(
        "SELECT id, bot_id, currency FROM bot_sales_personas "
        "WHERE owner_id=$1 ORDER BY created_at DESC", OWNER)
    sp.list_personas.assert_not_awaited()
    if expected_id is None:
        assert result == {}
        sp.list_faq.assert_not_awaited()
        sp.list_products.assert_not_awaited()
    else:
        assert result == {"faqs": [], "products": [], "currency": currency}
        sp.list_faq.assert_awaited_once_with(pool, expected_id, active_only=True)
        sp.list_products.assert_awaited_once_with(pool, expected_id, active_only=True)
