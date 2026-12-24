"""Opaque user payloads must never reach a provider, even by default."""
import pytest

from services import ai_claude, ai_gateway, autodev


@pytest.mark.parametrize("kind", ["chat", "complete", "image"])
async def test_gateway_refuses_before_quota_or_network(monkeypatch, kind):
    calls = []

    async def quota(*args, **kwargs):
        calls.append("quota")
        return False, {}

    monkeypatch.setattr(ai_gateway, "check_limit", quota)
    if kind == "chat":
        reply = await ai_gateway.chat([{"role": "user", "content": "synthetic private note"}],
                                      owner_id=42, prefer_provider="openai")
        assert reply.privacy_blocked and not reply.ok
        assert not reply.providers and not reply.limited
    elif kind == "image":
        reply = await ai_gateway.describe_image(b"\x89PNG\r\n\x1a\nTEST", owner_id=42)
        assert reply.privacy_blocked and not reply.ok
        assert not reply.providers and not reply.limited
    else:
        assert await ai_gateway.complete("synthetic private note", owner_id=42) is None
    assert calls == []


@pytest.mark.parametrize("kind", ["chat", "complete", "usage", "image"])
async def test_claude_direct_refuses_before_credentials(monkeypatch, kind):
    calls = []

    def enabled():
        calls.append("credentials")
        return False

    monkeypatch.setattr(ai_claude, "enabled", enabled)
    with pytest.raises(RuntimeError, match="внешняя передача запрещена"):
        if kind == "chat":
            await ai_claude.chat("synthetic system", [{"role": "user", "content": "private"}])
        elif kind == "image":
            await ai_claude.describe_image("synthetic system", "QUJD", "image/png", "private")
        elif kind == "usage":
            await ai_claude.complete_with_usage("synthetic system", "private")
        else:
            await ai_claude.complete("synthetic system", "private")
    assert calls == []


async def test_autodev_refuses_before_loading_provider_or_repository(monkeypatch):
    monkeypatch.setattr(autodev, "enabled", lambda: True)
    calls = []
    def settings():
        calls.append("settings")
        return {"token": ""}
    async def notify(*args, **kwargs):
        calls.append("notify")
    monkeypatch.setattr(autodev, "settings", settings)
    monkeypatch.setattr(autodev, "_notify", notify)
    result = await autodev.run_once(None, None)
    assert result.get("privacy_blocked") is True
    assert calls == []


@pytest.mark.parametrize("local_only", [False, True])
async def test_caller_flag_cannot_authorize_opaque_input(monkeypatch, local_only):
    class Opaque:
        def __str__(self):
            raise AssertionError("must not serialize opaque inputs")
        def __bool__(self):
            raise AssertionError("must not examine opaque inputs")
    def forbidden(*args, **kwargs):
        raise AssertionError("provider or accounting access")
    from services import ai_providers
    monkeypatch.setattr(ai_providers, "configured_providers", forbidden)
    monkeypatch.setattr(ai_providers, "refresh_openrouter_models", forbidden)
    monkeypatch.setattr(ai_claude, "_make_client", forbidden)
    monkeypatch.setattr(ai_gateway, "_pool", forbidden)
    result = await ai_gateway.chat([{"role": "user", "content": Opaque()}], local_only=local_only)
    assert result.errors == [ai_gateway.PRIVACY_MESSAGE] and result.privacy_blocked
    assert await ai_gateway.complete(Opaque(), system=Opaque(), local_only=local_only) is None
    result = await ai_gateway.describe_image(Opaque(), hint=Opaque(), local_only=local_only)
    assert result.privacy_blocked and result.input_tokens == result.output_tokens == 0


async def test_autodev_direct_model_call_never_falls_back(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("provider or accounting access")
    monkeypatch.setattr(ai_gateway, "chat", forbidden)
    monkeypatch.setattr(ai_claude, "enabled", forbidden)
    monkeypatch.setattr(ai_claude, "complete_with_usage", forbidden)
    for provider in ["auto", "anthropic", "openai"]:
        assert await autodev.ask_model("private source", "private report", 100, provider=provider) == (None, 0, "")


async def test_blocked_result_cannot_be_recorded(monkeypatch):
    def forbidden():
        raise AssertionError("no accounting access")
    monkeypatch.setattr(ai_gateway, "_pool", forbidden)
    await ai_gateway._record(42, ai_gateway.TASK_BACKGROUND, ai_gateway.AiReply(privacy_blocked=True))


async def test_background_autodev_stays_idle_without_local_inference(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("no settings, data, or repository access")
    monkeypatch.setattr(autodev, "enabled", lambda: True)
    monkeypatch.setattr(autodev, "settings", forbidden)
    monkeypatch.setattr(autodev, "load_state", forbidden)
    monkeypatch.setattr(autodev, "run_once", forbidden)
    sleeps = []

    async def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 2:
            raise TimeoutError("test stop")
    monkeypatch.setattr(autodev.asyncio, "sleep", sleep)
    with pytest.raises(TimeoutError, match="test stop"):
        await autodev.run(None, None)
    assert sleeps == [120, 600]
