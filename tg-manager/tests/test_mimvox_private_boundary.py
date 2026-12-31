"""Private/arbitrary synthesis never enters an unverified provider."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services import mimvox, mini_app_mimvox, owner_voice

_PRIVATE = "synthetic owner private revenue 123456 UAH"
_PAYLOAD = {"text": _PRIVATE, "voice": "own-voice", "consent": True}


def _forbid_provider(monkeypatch):
    settings = Mock(side_effect=AssertionError("Provider configuration must not be inspected"))
    session = Mock(side_effect=AssertionError("Provider transport must not be opened"))
    monkeypatch.setattr(mimvox, "settings", settings)
    monkeypatch.setattr(mimvox.aiohttp, "ClientSession", session)
    return settings, session


@pytest.mark.asyncio
async def test_unverified_overview_never_discovers_provider(monkeypatch):
    settings, session = _forbid_provider(monkeypatch)
    receipt = await mimvox.Client().overview(701)
    assert receipt["privacy_blocked"] is True
    assert receipt["ready"] is False and receipt["voices"] == []
    assert receipt["configured"] is None and receipt["enabled"] is None
    assert "локальн" in receipt["message"].lower()
    settings.assert_not_called()
    session.assert_not_called()


@pytest.mark.asyncio
async def test_arbitrary_synthesis_denied_before_provider_and_payload(monkeypatch):
    settings, session = _forbid_provider(monkeypatch)
    client = mimvox.Client()
    for invalid in ({**_PAYLOAD, "consent": False}, {**_PAYLOAD, "text": ""}):
        with pytest.raises(mimvox.MimvoxError) as exc:
            await client.speech(701, invalid)
        assert exc.value.status == 400
    with pytest.raises(mimvox.MimvoxError) as exc:
        await client.speech(701, _PAYLOAD)
    assert exc.value.status == 422 and exc.value.privacy_blocked is True
    assert _PRIVATE not in str(exc.value)
    settings.assert_not_called()
    session.assert_not_called()


@pytest.mark.parametrize("readiness", [False, None, 1, "true", RuntimeError("synthetic failure")])
@pytest.mark.asyncio
async def test_only_literal_true_attestation_can_allow_discovery(monkeypatch, readiness):
    probe = Mock(side_effect=readiness) if isinstance(readiness, Exception) else Mock(return_value=readiness)
    monkeypatch.setattr(mimvox, "local_synthesis_available", probe)
    settings, session = _forbid_provider(monkeypatch)
    client = mimvox.Client()
    assert (await client.overview(701))["privacy_blocked"] is True
    with pytest.raises(mimvox.MimvoxError) as exc:
        await client.speech(701, _PAYLOAD)
    assert exc.value.privacy_blocked is True
    settings.assert_not_called()
    session.assert_not_called()


@pytest.mark.asyncio
async def test_private_report_never_constructs_synthesis_client(monkeypatch):
    client = Mock(side_effect=AssertionError("No private synthesis provider client"))
    monkeypatch.setattr(mimvox, "Client", client)
    assert await owner_voice.voice_bytes(701, _PRIVATE) is None
    client.assert_not_called()


@pytest.mark.asyncio
async def test_owner_report_preserves_human_text_fallback(monkeypatch):
    from bot.handlers import owner_voice as handler

    monkeypatch.setattr(owner_voice, "enabled", AsyncMock(return_value=True))
    monkeypatch.setattr(owner_voice, "hear_owner", AsyncMock(return_value="сколько денег"))
    from services import sales_senses
    monkeypatch.setattr(sales_senses, "speech_ready", lambda: True)
    monkeypatch.setattr(owner_voice, "numbers", AsyncMock(return_value={
        "people": 3, "orders": 1, "money": {"UAH": 12345600}, "waiting": 1,
    }))
    client = Mock(side_effect=AssertionError("No private synthesis provider client"))
    monkeypatch.setattr(mimvox, "Client", client)
    monkeypatch.setattr(handler, "terminal_kb", lambda: None)
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=701),
        voice=SimpleNamespace(duration=5, file_id="synthetic", file_size=12),
        answer=AsyncMock(), answer_voice=AsyncMock(),
    )
    await handler.heard_owner(message, pool=object())
    client.assert_not_called()
    message.answer_voice.assert_not_awaited()
    message.answer.assert_awaited_once()
    delivered = message.answer.await_args.args[0]
    assert "123456 UAH" in delivered
    assert "ответ текстом" in delivered and "Приватная озвучка" in delivered


@pytest.mark.asyncio
async def test_signed_routes_return_typed_privacy_refusal_without_provider(monkeypatch):
    from services import mini_app_api as api
    from services.mini_app_auth import make_token

    monkeypatch.setattr(api, "_bot_token", lambda: "123456:mimvox-boundary-test-secret")
    app = web.Application()
    mini_app_mimvox.setup_routes(app, None)
    async with TestClient(TestServer(app)) as client:
        settings = Mock(side_effect=AssertionError("No provider discovery"))
        monkeypatch.setattr(mimvox, "settings", settings)
        path = "/api/miniapp/mimvox"
        assert (await client.get(path)).status == 401
        assert (await client.post(path + "/speech", json=_PAYLOAD)).status == 401
        auth = {"Authorization": "Bearer " + make_token(701, api._bot_token())}
        resp = await client.get(path, headers=auth)
        body = await resp.json()
        assert resp.status == 200 and body["privacy_blocked"] is True
        assert body["ready"] is False and body["voices"] == []
        resp = await client.post(path + "/speech", headers=auth, json=_PAYLOAD)
        body = await resp.json()
        assert resp.status == 422 and body["ok"] is False and body["privacy_blocked"] is True
        assert _PRIVATE not in str(body)
        settings.assert_not_called()


@pytest.mark.asyncio
async def test_typed_privacy_refusal_never_echoes_exception_text(monkeypatch, caplog):
    from services import mini_app_api as api
    from services.mini_app_auth import make_token

    monkeypatch.setattr(api, '_bot_token', lambda: '123456:mimvox-boundary-test-secret')
    synthetic_private = 'Секретный синтетический текст: fixture-private-speech-987'
    blocked = AsyncMock(side_effect=mimvox.MimvoxError(synthetic_private, 502, privacy_blocked=True))
    monkeypatch.setattr(mimvox.Client, 'speech', blocked)
    app = web.Application()
    mini_app_mimvox.setup_routes(app, None)
    async with TestClient(TestServer(app)) as client:
        auth = {'Authorization': 'Bearer ' + make_token(701, api._bot_token())}
        resp = await client.post('/api/miniapp/mimvox/speech', headers=auth, json=_PAYLOAD)
        body = await resp.json()
        assert synthetic_private not in str(body) and synthetic_private not in caplog.text
        assert resp.status == 422
        assert body == {'ok': False, 'privacy_blocked': True, 'error': mimvox.PRIVATE_SYNTHESIS_MESSAGE}
        blocked.assert_awaited_once()
