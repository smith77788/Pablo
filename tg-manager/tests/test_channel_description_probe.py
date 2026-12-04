"""Transport-only tests: no token, session, or request touches Telegram."""
from __future__ import annotations

import json

import aiohttp
import pytest

from services import channel_description_probe as check

TOKEN = "42:fixture_secret"
BOT = {"id": 42, "is_bot": True}
DIALOG_ID = -1_000_000_000_005
CHAT = {"id": DIALOG_ID, "type": "channel", "description": "Existing"}
MEMBER = {"user": BOT, "status": "administrator", "can_change_info": True}


class Response:
    def __init__(self, body, status=200):
        self.body = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.status = status
        self.content = self

    async def iter_chunked(self, size):
        for start in range(0, len(self.body), size):
            yield self.body[start:start+size]

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass


def ok(result):
    return Response({"ok": True, "result": result})


@pytest.fixture
def transport(monkeypatch):
    class Transport:
        responses = []
        requests = []
        options = None

        def __init__(self, **options):
            Transport.options = options

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        def post(self, url, **kwargs):
            Transport.requests.append((url, kwargs))
            response = Transport.responses.pop(0)
            if isinstance(response, Exception):
                raise response
            return response

    monkeypatch.setattr(check.aiohttp, "ClientSession", Transport)
    return Transport


@pytest.mark.asyncio
@pytest.mark.parametrize("channel_id", (5, DIALOG_ID))
async def test_verified_exact_numeric_channel_and_permission(transport, channel_id):
    transport.responses = [ok(BOT), ok(CHAT), ok(MEMBER)]
    assert await check.probe(TOKEN, 42, channel_id) == {
        "status": "verified", "reason": "channel_rights_verified",
        "description": "Existing", "retry_after": None,
    }
    assert transport.requests == [
        (f"https://api.telegram.org/bot{TOKEN}/{method}", {"json": params, "allow_redirects": False})
        for method, params in [
            ("getMe", {}), ("getChat", {"chat_id": DIALOG_ID}),
            ("getChatMember", {"user_id": 42, "chat_id": DIALOG_ID}),
        ]
    ]
    assert transport.options["trust_env"] is False and transport.options["timeout"].total == 4


@pytest.mark.asyncio
async def test_creator_and_absent_description(transport):
    transport.responses = [ok(BOT), ok({"id": DIALOG_ID, "type": "channel"}),
                           ok({"user": BOT, "status": "creator"})]
    result = await check.probe(TOKEN, 42, 5)
    assert result["status"] == "verified" and result["description"] == ""


@pytest.mark.asyncio
@pytest.mark.parametrize(("payloads", "status", "reason"), [
    ([{"id": 43, "is_bot": True}], "denied", "bot_identity_mismatch"),
    ([{"id": "42", "is_bot": True}], "denied", "bot_identity_mismatch"),
    ([{"id": 42, "is_bot": 1}], "denied", "bot_identity_mismatch"),
    ([BOT, {"id": DIALOG_ID+1, "type": "channel"}], "denied", "channel_identity_mismatch"),
    ([BOT, {"id": DIALOG_ID, "type": "supergroup"}], "denied", "channel_identity_mismatch"),
    ([BOT, {**CHAT, "description": None}], "unknown", "invalid_description"),
    ([BOT, {**CHAT, "description": TOKEN}], "unknown", "invalid_description"),
    ([BOT, CHAT, {**MEMBER, "user": {"id": 43, "is_bot": True}}], "denied", "member_identity_mismatch"),
    ([BOT, CHAT, {**MEMBER, "can_change_info": False}], "denied", "change_info_forbidden"),
    ([BOT, CHAT, {**MEMBER, "status": "member"}], "denied", "change_info_forbidden"),
    ([BOT, CHAT, {**MEMBER, "can_change_info": "true"}], "unknown", "unexpected_member_response"),
    ([BOT, CHAT, {**MEMBER, "can_change_info": 1}], "unknown", "unexpected_member_response"),
])
async def test_missing_rights_or_malformed_data_fail_closed(transport, payloads, status, reason):
    transport.responses = [ok(p) for p in payloads]
    assert await check.probe(TOKEN, 42, 5) == {
        "status": status, "reason": reason, "description": None, "retry_after": None,
    }
    assert len(transport.requests) == len(payloads)


@pytest.mark.asyncio
@pytest.mark.parametrize(("response", "status", "reason", "retry"), [
    (Response({"ok": False, "parameters": {"retry_after": 17}, "description": TOKEN}, 429),
     "rate_limited", "api_rate_limited", 17),
    (Response({"ok": False, "error_code": 429, "parameters": {"retry_after": True}}, 200),
     "rate_limited", "api_rate_limited", None),
    (Response(b"bad json", 429), "rate_limited", "api_rate_limited", None),
    (Response({"description": TOKEN}, 403), "denied", "api_denied", None),
    (Response({"description": TOKEN}, 302), "unknown", "unexpected_redirect", None),
    (Response({"description": TOKEN}, 500), "unknown", "upstream_unavailable", None),
    (Response(b"x" * 65537), "unknown", "unexpected_api_response", None),
    (TimeoutError(TOKEN), "unknown", "probe_timeout", None),
    (aiohttp.ClientConnectionError(TOKEN), "unknown", "probe_transport_error", None),
])
async def test_transport_errors_sanitized_and_never_retried(transport, response, status, reason, retry):
    transport.responses = [response]
    assert await check.probe(TOKEN, 42, 5) == {
        "status": status, "reason": reason, "description": None, "retry_after": retry,
    }
    assert len(transport.requests) == 1


def test_official_channel_id_boundary_mapping():
    assert check._channel_dialog_id(1) == -1_000_000_000_001
    assert check._channel_dialog_id(997_852_516_352) == -1_997_852_516_352
    assert check._channel_dialog_id(-1_997_852_516_352) == -1_997_852_516_352


@pytest.mark.asyncio
@pytest.mark.parametrize("channel_id", (True, 0, -5, "-1000000000005", -1_000_000_000_000,
                                        -1_997_852_516_353, 997_852_516_353, 1_002_147_483_649))
async def test_other_scopes_are_rejected_without_request(transport, channel_id):
    assert (await check.probe(TOKEN, 42, channel_id))["reason"] == "invalid_probe_input"
    assert not transport.requests and transport.options is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("token", "bot_id"), (("42:x/../../other", 42), (TOKEN, True), (TOKEN, "42")))
async def test_reject_invalid_token_or_bot_id_without_request(transport, token, bot_id):
    assert (await check.probe(token, bot_id, 5))["reason"] == "invalid_probe_input"
    assert not transport.requests
