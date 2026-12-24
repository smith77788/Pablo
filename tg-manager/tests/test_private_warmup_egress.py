"""Private dialogue and image inputs must not cross a model boundary."""
import asyncio
from types import SimpleNamespace as NS

from services import ai_claude, ai_gateway, ai_providers, chat_warmup as cw, spintax_ai

PRIVATE = "SYNTHETIC_PRIVATE_DIALOGUE"


def test_private_dialogue_refuses_before_any_provider_or_prompt(monkeypatch):
    calls = []
    async def fake_gateway(*a, **k):
        calls.append("gateway")
        return ag_reply
    async def fake_claude(*a, **k):
        calls.append("claude")
        return "synthetic response"
    async def fake_spintax(*a, **k):
        calls.append("spintax")
        return "synthetic response"
    async def fake_groq(*a, **k):
        calls.append("groq")
        return "synthetic response", ""
    ag_reply = ai_gateway.AiReply(text="synthetic response")
    def configured():
        calls.append("provider discovery")
        return [NS(name="synthetic")]
    monkeypatch.setattr(ai_providers, "configured_providers", configured)
    monkeypatch.setattr(ai_claude, "enabled", lambda: True)
    monkeypatch.setattr(ai_gateway, "chat", fake_gateway)
    monkeypatch.setattr(ai_claude, "complete", fake_claude)
    monkeypatch.setattr(spintax_ai, "complete", fake_spintax)
    monkeypatch.setattr(cw, "_groq_complete_detailed", fake_groq)
    recent = [{"id": 1, "text": PRIVATE, "sender_name": PRIVATE}]
    for engine in (None, {"provider": "synthetic", "model": "local", "owner_id": 1}):
        text, reason = asyncio.run(cw.generate_reply_detailed(
            PRIVATE, recent, recent[0], PRIVATE, "engage", engine=engine))
        assert text is None and "конфиденциальност" in reason.lower()
        assert PRIVATE not in reason and not calls


def test_private_photo_does_not_download_or_reuse_cached_description(monkeypatch):
    calls = []
    async def download(*a, **k):
        calls.append("download")
        return b"\xff\xd8\xff"
    async def describe(*a, **k):
        calls.append("vision")
        return ai_gateway.AiReply(text=PRIVATE)
    monkeypatch.setattr(ai_gateway, "describe_image", describe)
    monkeypatch.setattr(cw, "_SEEN_PHOTOS", {"fixture:1": PRIVATE}, raising=False)
    photo = NS(id=1, media=type("MessageMediaPhoto", (), {})())
    recent = [{"id": 1, "text": "synthetic caption", "is_fleet": False}]
    before = [dict(recent[0])]
    for key in ("uncached", "fixture"):
        assert not asyncio.run(cw.see_photo(NS(download_media=download), [photo], recent,
                                            last_seen=0, chat_key=key, owner_id=1))
        assert recent == before and not calls


def test_legacy_direct_model_wrapper_refuses_without_provider_discovery(monkeypatch):
    calls = []
    def configured():
        calls.append("provider discovery")
        return []
    monkeypatch.setattr(ai_providers, "configured_providers", configured)
    text, reason = asyncio.run(cw._groq_complete_detailed(PRIVATE, PRIVATE))
    assert text is None and "конфиденциальност" in reason.lower()
    assert not calls and PRIVATE not in reason


def test_privacy_diagnostic_stays_visible_without_accounts_or_if_read_fails(monkeypatch):
    calls = []
    def config():
        calls.append("provider discovery")
        return []
    monkeypatch.setattr(ai_providers, "configured_providers", config)
    async def fail(*a, **k):
        raise RuntimeError("synthetic read failed")
    monkeypatch.setattr(cw, "fleet_availability", fail)
    for ids in ([], [1]):
        out = asyncio.run(cw.diagnose(None, 1, {"id": 1, "account_ids": ids}))
        assert cw.privacy_reason() in out["global"]
        assert out["ready"] == 0 and not calls
