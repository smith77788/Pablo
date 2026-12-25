"""Локальная разметка обложек и запрет непрозрачной внешней генерации."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from services import community_cover as cover
from services import community_post_format as pf

URL = "https://infragram.example/media/u/" + "a" * 32


def _run(coro):
    return asyncio.run(coro)


def test_cover_line_round_trip():
    body = "> крючок\n\nТекст"
    with_img = cover.with_cover(body, URL)
    assert with_img.startswith(f"![]({URL})\n\n> крючок") and cover.has_cover(with_img)
    # Вторую обложку не добавляем, старую можно заменить.
    assert cover.with_cover(with_img, URL + "b") == with_img
    assert cover.strip_cover(with_img) == body
    assert cover.with_cover(body, "") == body


def test_cover_renders_above_text_in_every_style():
    body = cover.with_cover("> крючок\n\nТекст поста", URL)
    rich, html_, plain = pf.build_attempts("Заголовок", body, style="rich")
    h = rich[2]["rich_message"]["html"]
    assert h.startswith(f'<h2>Заголовок</h2><figure><img src="{URL}"/></figure><blockquote>')
    assert html_[2]["link_preview_options"] == {"url": URL, "prefer_large_media": True, "show_above_text": True}
    assert URL not in html_[2]["text"]
    preview = pf.preview_html("Заголовок", body)
    assert f'<img src="/media/u/{"a" * 32}"' in preview


def _tripwires(monkeypatch):
    from services import ai_gateway, ai_providers, community_ai, media_uploads, security
    calls = []

    def block(*args, **kwargs):
        calls.append("unexpected access")
        raise AssertionError("opaque cover generation must not access data or services")

    for module, name in (
        (ai_gateway, "complete"), (ai_providers, "configured_providers"),
        (community_ai, "merge_settings"), (pf, "parse"),
        (media_uploads, "store"), (media_uploads, "public_url"),
        (security, "public_http_session"), (cover, "public_base"),
    ):
        monkeypatch.setattr(module, name, block)
    return calls, block


def test_scene_prompt_refuses_before_parsing_or_model_call(monkeypatch):
    calls, _ = _tripwires(monkeypatch)
    assert _run(cover.scene_prompt({}, "fixture title", "fixture post")) == ""
    assert calls == []


def test_free_image_refuses_before_provider_discovery(monkeypatch):
    calls, block = _tripwires(monkeypatch)
    for name in ("_gemini", "_openrouter", "_pollinations"):
        monkeypatch.setattr(cover, name, block)
    assert _run(cover.generate_free_image("fixture prompt")) is None
    assert calls == []


def test_direct_post_json_refuses_before_transport(monkeypatch):
    calls, _ = _tripwires(monkeypatch)
    assert _run(cover._post_json("https://fixture.invalid", {}, {})) is None
    assert calls == []


def test_direct_provider_helpers_refuse_before_transport(monkeypatch):
    calls, block = _tripwires(monkeypatch)
    monkeypatch.setattr(cover, "_post_json", block)
    provider = SimpleNamespace(api_key="fixture", base_url="https://fixture.invalid")
    assert _run(cover._gemini(provider, "fixture prompt")) is None
    assert _run(cover._openrouter(provider, "fixture prompt")) is None
    assert _run(cover._pollinations("fixture prompt")) is None
    assert calls == []


def test_make_cover_refuses_before_reading_settings_or_storing(monkeypatch):
    calls, block = _tripwires(monkeypatch)
    monkeypatch.setattr(cover, "scene_prompt", block)
    monkeypatch.setattr(cover, "generate_free_image", block)

    class Unreadable(dict):
        def get(self, *args, **kwargs):
            return block(*args, **kwargs)

        def __getitem__(self, key):
            return block(key)

    for com in (Unreadable(), {"owner_id": 7, "ai_settings": {"cover_images": True}},
                {"owner_id": 7, "ai_settings": {"cover_images": False}}):
        assert _run(cover.make_cover(None, com, "fixture title", "fixture post")) == ""
    assert calls == []


def test_public_base_uses_https_origin(monkeypatch):
    import config
    monkeypatch.setattr(config, "PUBLIC_BASE_URL", "", raising=False)
    monkeypatch.setattr(config, "MINI_APP_URL", "https://app.example/miniapp/index.html?x=1", raising=False)
    assert cover.public_base() == "https://app.example"
    monkeypatch.setattr(config, "MINI_APP_URL", "http://insecure.example", raising=False)
    assert cover.public_base() == ""


def test_settings_default_on_and_switchable():
    from services import community_ai as cai
    assert cai.DEFAULT_SETTINGS["cover_images"] is True
    assert cai.clean_settings({"cover_images": False}, {})["cover_images"] is False
    assert "kb_update" not in cai.COVER_KINDS and "post" in cai.COVER_KINDS
