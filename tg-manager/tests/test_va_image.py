"""ИИ-иллюстрации вирт.администратора: решение «по смыслу» + генерация + доставка.

Владелец: «если к посту по смыслу нужно изображение — добавляем, если нет —
пропускаем», провайдеры — «те, что уже заданы у нас». Картинку в очередь не
кладём: в операцию уходит лёгкий media_prompt, op_worker генерирует байты.
Fail-open: нет провайдера/ключа или сбой — пост уходит текстом.
"""
from __future__ import annotations

import inspect

import pytest
from services import va_image

from tests.worker_source import worker_source

# ── Fixed public catalogue generation (separate from private post selection) ──

@pytest.mark.asyncio
async def test_decide_uses_fixed_public_batch_and_strict_gate(monkeypatch):
    from services import ai_gateway, va_catalog
    seen = []

    async def fake_complete(prompt, **kw):
        seen.append((prompt, kw))
        return "public fixture response"

    monkeypatch.setattr(ai_gateway, "complete", fake_complete)
    assert await va_image.decide_illustration() == "public fixture response"
    assert len(seen) == 1
    assert seen[0][0] == va_catalog.PUBLIC_BATCH
    assert seen[0][1]["system"] == va_catalog.SYSTEM
    assert seen[0][1]["task"] == ai_gateway.TASK_BACKGROUND
    assert seen[0][1]["va_public_catalog"] is True
    assert seen[0][1]["max_tokens"] == 6000


@pytest.mark.asyncio
async def test_decide_unavailable(monkeypatch):
    async def no_model(*a, **kw):
        return None
    monkeypatch.setattr("services.ai_gateway.complete", no_model)
    assert await va_image.decide_illustration() is None


def test_local_decision_refuses_short_quote_or_unmatched():
    from services import va_catalog
    assert va_catalog.select_local("ок", cache_ready=True).kind == "none"
    assert va_catalog.select_local("Цитата про аналитику и метрики", cache_ready=True).kind == "none"
    assert va_catalog.select_local("Достаточно длинный частный текст без совпадения", cache_ready=True).kind == "none"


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
async def test_publish_adds_catalog_token_when_illustration_needed(monkeypatch):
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

    async def fake_token(pool, topic):
        assert topic == "analytics"
        return "v1:" + "a"*64 + ":analytics"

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
    monkeypatch.setattr("services.va_catalog.token_for", fake_token)
    monkeypatch.setattr("services.va_references.list_refs", fake_list_refs)
    monkeypatch.setattr("services.operation_bus.submit", fake_submit)

    op_id = await ca.publish(None, 7, 8, "Новые метрики и аналитика, подробный отчёт", "анонс")
    assert op_id == 555
    assert captured["params"]["media_catalog_token"] == "v1:" + "a"*64 + ":analytics"
    assert "media_prompt" not in captured["params"]
    assert "require_media" not in captured["params"], \
        "ИИ-картинка не должна быть обязательной (сбой генерации → текстом)"
    # приоритет: фото из референса, если есть; ИИ — fallback
    assert captured["params"].get("media_ref_from") == ["@ref1", "ref2"], \
        "референсы канала не переданы в операцию как первый источник медиа"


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
