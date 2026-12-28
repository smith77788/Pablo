"""ИИ-иллюстрации вирт.администратора: решение «по смыслу» + генерация + доставка.

Непроверенный черновик не передаётся провайдеру для опционального решения.
Готовые фото и отдельный media_prompt сохраняют прежние пути доставки.
Публикация без необязательной картинки сохраняет текстовый fallback.
"""
from __future__ import annotations

import inspect

import pytest
from services import va_image

from tests.worker_source import worker_source

# ── decide_illustration ───────────────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("reply", [
    '{"need": true, "prompt": "synthetic reference image"}',
    '{"need": false, "prompt": ""}',
    None,
    RuntimeError("synthetic unavailable model"),
])
async def test_unclassified_draft_never_reaches_provider(monkeypatch, reply):
    """Even an affirmative model reply must not receive a pre-publication draft."""
    from services import ai_gateway, ai_providers
    import builtins

    calls = []
    async def fake_complete(*args, **kwargs):
        calls.append("complete")
        if isinstance(reply, Exception):
            raise reply
        return reply

    def fake_providers():
        calls.append("providers")
        return []

    monkeypatch.setattr(ai_gateway, "complete", fake_complete)
    monkeypatch.setattr(ai_providers, "configured_providers", fake_providers)
    original_import = builtins.__import__
    def tracked_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name in ("services.ai_gateway", "services.ai_providers") or (
                name == "services" and set(fromlist or ()) & {"ai_gateway", "ai_providers"}):
            calls.append("import")
        return original_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", tracked_import)
    result = await va_image.decide_illustration(
        "Synthetic unpublished internal draft, fixture-only identifier",
        "Synthetic nonpublic editorial pillar")
    assert calls == [], "unclassified draft crossed the decision boundary"
    assert result == (False, "")


@pytest.mark.asyncio
async def test_decide_skips_too_short():
    assert await va_image.decide_illustration("ок", "") == (False, "")


# ── generate_image_bytes ──────────────────────────────────────────────────────

class _Prov:
    def __init__(self, name):
        self.name = name
        self.api_key = "k"
        self.base_url = "https://api.openai.com/v1"


@pytest.mark.asyncio
async def test_generate_uses_openai_first(monkeypatch):
    monkeypatch.setattr("services.ai_providers.configured_providers",
                        lambda: [_Prov("openai"), _Prov("gemini")])

    async def fake_openai(provider, prompt):
        assert provider.name == "openai"
        return b"IMGDATA"
    monkeypatch.setattr(va_image, "_openai_image", fake_openai)
    out = await va_image.generate_image_bytes("a cat")
    assert out == b"IMGDATA"


@pytest.mark.asyncio
async def test_generate_failopen_when_no_provider(monkeypatch):
    monkeypatch.setattr("services.ai_providers.configured_providers", lambda: [])
    assert await va_image.generate_image_bytes("a cat") is None


@pytest.mark.asyncio
async def test_generate_empty_prompt_is_none():
    assert await va_image.generate_image_bytes("") is None


# ── Интеграция в op_worker (доставка по media_prompt) ─────────────────────────

def test_op_worker_generates_from_media_prompt():
    src = worker_source()  # ядро и драйверы (R7)
    assert "media_prompt" in src and "va_image.generate_image_bytes" in src, (
        "op_worker не генерирует картинку по media_prompt")


# ── Интеграция в publish (решение + media_prompt в операцию) ──────────────────

@pytest.mark.asyncio
async def test_publish_adds_media_prompt_when_illustration_needed(monkeypatch):
    from services import channel_admin as ca

    captured = {}

    async def fake_eligible(pool, owner_id, channel_id):
        return [1]

    async def fake_channel_row(pool, owner_id, channel_id):
        return {"title": "Кафе"}

    class _VM:
        MediaError = ca.__dict__.get("ChannelAdminError", Exception)

        @staticmethod
        async def get_photo(*a, **k):
            return None

        @staticmethod
        async def choose_photo(*a, **k):
            return None

        @staticmethod
        def caption_fits(t):
            return True

    async def fake_decide(text, pillar=""):
        return True, "nice photo prompt"

    async def fake_list_refs(pool, owner_id, channel_id):
        return [{"username": "@ref1"}, {"ref_username": "ref2"}]

    async def fake_submit(pool, owner_id, op_type, params, **k):
        captured["params"] = params
        return 555

    monkeypatch.setattr(ca, "eligible_accounts" if hasattr(ca, "eligible_accounts") else "channel_row",
                        fake_channel_row, raising=False)
    monkeypatch.setattr(ca, "channel_row", fake_channel_row)
    monkeypatch.setattr("services.va_control.eligible_accounts", fake_eligible)
    monkeypatch.setattr("services.va_media.get_photo", _VM.get_photo)
    monkeypatch.setattr("services.va_media.choose_photo", _VM.choose_photo)
    monkeypatch.setattr("services.va_media.caption_fits", _VM.caption_fits)
    monkeypatch.setattr("services.va_image.decide_illustration", fake_decide)
    monkeypatch.setattr("services.va_references.list_refs", fake_list_refs)
    monkeypatch.setattr("services.operation_bus.submit", fake_submit)

    op_id = await ca.publish(None, 7, 8, "Достаточно длинный текст поста про кофе", "анонс")
    assert op_id == 555
    assert captured["params"].get("media_prompt") == "nice photo prompt", \
        "media_prompt не попал в операцию публикации"
    assert "require_media" not in captured["params"], \
        "ИИ-картинка не должна быть обязательной (сбой генерации → текстом)"
    # приоритет: фото из референса, если есть; ИИ — fallback
    assert captured["params"].get("media_ref_from") == ["@ref1", "ref2"], \
        "референсы канала не переданы в операцию как первый источник медиа"


@pytest.mark.asyncio
@pytest.mark.parametrize("selection", ["none", "explicit", "selected", "disabled"])
async def test_publish_unclassified_without_provider_preserves_stored_media(monkeypatch, selection):
    """Actual publish entry point; isolate final submission, no account/provider action."""
    from services import channel_admin as ca, va_media, va_control, va_links
    from services import va_references, operation_bus, ai_gateway, ai_providers

    calls = []
    captured = []
    text = "Synthetic unpublished internal draft for fixture verification"
    pillar = "Synthetic private editorial pillar"

    async def eligible(pool, owner, channel):
        assert (owner, channel) == (7, 8)
        return [1]

    async def channel_row(pool, owner, channel):
        assert (owner, channel) == (7, 8)
        return {"title": "Fixture"}

    async def prepare(pool, owner, channel, body, rubric):
        assert (owner, channel) == (7, 8)
        return body, None

    async def get_photo(pool, owner, channel, media_id):
        assert (owner, channel, media_id) == (7, 8, 17)
        calls.append("explicit")
        return {"file_id": "synthetic-stored-photo"}

    async def choose_photo(pool, owner, channel, body):
        assert (owner, channel) == (7, 8)
        calls.append("choose")
        return {"file_id": "synthetic-selected-photo"} if selection == "selected" else None

    async def model(*a, **k):
        calls.append("provider")
        return '{"need":true,"prompt":"synthetic image prompt"}'

    def providers():
        calls.append("providers")
        return []

    async def refs(*a, **k):
        calls.append("refs")
        return [{"username": "@synthetic_reference"}]

    async def submit(pool, owner, op_type, params, **kw):
        assert owner == 7 and op_type == "mass_publish"
        captured.append(params)
        return 555

    monkeypatch.setattr(va_control, "eligible_accounts", eligible)
    monkeypatch.setattr(ca, "channel_row", channel_row)
    monkeypatch.setattr(va_links, "prepare", prepare)
    monkeypatch.setattr(va_media, "get_photo", get_photo)
    monkeypatch.setattr(va_media, "choose_photo", choose_photo)
    monkeypatch.setattr(ai_gateway, "complete", model)
    monkeypatch.setattr(ai_providers, "configured_providers", providers)
    monkeypatch.setattr(va_references, "list_refs", refs)
    monkeypatch.setattr(operation_bus, "submit", submit)

    assert await ca.publish(None, 7, 8, text, pillar,
                            media_id=17 if selection == "explicit" else None,
                            select_media=selection != "disabled") == 555
    assert calls == (["explicit"] if selection == "explicit" else
                     [] if selection == "disabled" else ["choose"])
    assert len(captured) == 1
    params = captured[0]
    assert params["text"] == text and params["pillar"] == pillar
    assert params["channel_ids"] == [8] and params["account_ids"] == [1]
    assert "media_prompt" not in params and "media_ref_from" not in params
    if selection in {"explicit", "selected"}:
        assert params["media_file_id"] == ("synthetic-stored-photo" if selection == "explicit"
                                           else "synthetic-selected-photo")
        assert params["require_media"] is True and params["media_type"] == "photo"
    else:
        assert "media_file_id" not in params and "require_media" not in params


@pytest.mark.asyncio
async def test_reference_media_first_then_ai(monkeypatch):
    """op_worker: сначала пробует фото из референса, ИИ — только если нет."""
    from services import op_worker

    async def fake_acc(pool, aid, owner_id):
        return {"id": aid, "session_str": "sess"}

    monkeypatch.setattr("database.db.get_account_for_telethon", fake_acc)

    # референс отдаёт фото → его и берём
    async def ref_ok(session, peer, *, _acc=None, limit=30):
        return b"REFPHOTO"
    monkeypatch.setattr("services.account_manager.fetch_channel_photo", ref_ok)
    got = await op_worker._reference_media_bytes(None, 7, ["@ref1"], [1])
    assert got == b"REFPHOTO"

    # референс без фото → None (op_worker дальше уйдёт в ИИ-генерацию)
    async def ref_none(session, peer, *, _acc=None, limit=30):
        return None
    monkeypatch.setattr("services.account_manager.fetch_channel_photo", ref_none)
    assert await op_worker._reference_media_bytes(None, 7, ["@ref1"], [1]) is None


def test_op_worker_tries_reference_before_ai():
    from services import op_worker
    src = inspect.getsource(op_worker._exec_mass_publish)
    i_ref = src.index("media_ref_from")
    i_ai = src.index("media_prompt")
    assert i_ref < i_ai, "в op_worker ИИ-генерация должна быть ПОСЛЕ попытки референса"


async def test_provider_image_url_cannot_reach_internal_network():
    """Адрес картинки из ответа провайдера — внешние данные. Обычный
    ClientSession скачивал http://127.0.0.1/… и отдавал байты в чат."""
    from aiohttp import web
    from aiohttp.test_utils import TestServer

    app = web.Application()
    app.router.add_get("/{t:.*}", lambda _r: web.Response(body=b"internal"))
    srv = TestServer(app, host="127.0.0.1")
    await srv.start_server()
    try:
        assert await va_image._download(f"http://127.0.0.1:{srv.port}/x") is None
        assert await va_image._download(f"https://127.0.0.1:{srv.port}/x") is None
    finally:
        await srv.close()
