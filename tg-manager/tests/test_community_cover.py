"""ИИ-обложки к постам сообществ: только бесплатные генераторы, сбой не роняет пост."""
from __future__ import annotations

import asyncio
import base64
from types import SimpleNamespace

import pytest

from services import community_cover as cover
from services import community_post_format as pf

def _png() -> bytes:
    import io

    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", (64, 36), (30, 60, 90)).save(out, "PNG")
    return out.getvalue()


PNG = _png()
URL = "https://infragram.example/media/u/" + "a" * 32


def _run(coro):
    return asyncio.run(coro)


def test_cover_line_round_trip():
    body = "Вступление в два предложения.\n\n## Часть\nТекст"
    with_img = cover.with_cover(body, URL)
    # Как в постах каналов: заголовок → вступление → картинка → остальное.
    assert with_img == f"Вступление в два предложения.\n\n![]({URL})\n\n## Часть\nТекст"
    assert cover.has_cover(with_img)
    # Вторую обложку не добавляем, старую можно заменить.
    assert cover.with_cover(with_img, URL + "b") == with_img
    assert cover.strip_cover(with_img) == body
    assert cover.with_cover(cover.strip_cover(with_img), URL + "b").count("![](") == 1
    assert cover.with_cover(body, "") == body
    # Тело из одного абзаца — картинка сверху; старая обложка сверху тоже снимается.
    assert cover.with_cover("Текст", URL) == f"![]({URL})\n\nТекст"
    assert cover.strip_cover(f"![]({URL})\n\nТекст") == "Текст"


def test_cover_renders_under_the_intro_in_every_style():
    body = cover.with_cover("Зачем читать.\n\nТекст поста", URL)
    rich, html_, plain = pf.build_attempts("Заголовок", body, style="rich")
    h = rich[2]["rich_message"]["html"]
    assert h.startswith(f'<h1>Заголовок</h1><p>Зачем читать.</p><figure><img src="{URL}"/></figure><p>Текст')
    # В обычном сообщении картинка — большое превью над текстом.
    assert html_[2]["link_preview_options"] == {"url": URL, "prefer_large_media": True, "show_above_text": True}
    assert URL not in html_[2]["text"]
    preview = pf.preview_html("Заголовок", body)
    assert f'<img src="/media/u/{"a" * 32}"' in preview
    assert preview.index("Зачем читать") < preview.index("<img")


def _providers(monkeypatch, names):
    from services import ai_providers
    monkeypatch.setattr(ai_providers, "configured_providers", lambda: [
        SimpleNamespace(name=n, api_key="fixture", base_url=f"https://{n}.invalid/v1beta/openai/") for n in names])


def test_only_free_generators_in_order(monkeypatch):
    calls = []

    def fake(name, result):
        async def run(*_a):
            calls.append(name)
            return result
        return run

    monkeypatch.setattr(cover, "_gemini", fake("gemini", None))
    monkeypatch.setattr(cover, "_openrouter", fake("openrouter", None))
    monkeypatch.setattr(cover, "_pollinations", fake("pollinations", PNG))
    # OpenAI подключён, но он платный — его генератор не зовётся вовсе.
    _providers(monkeypatch, ["openai", "gemini", "openrouter"])
    # Готовая обложка — целая картинка, приведённая к JPEG.
    assert _run(cover.generate_free_image("scene")).startswith(b"\xff\xd8")
    assert calls == ["gemini", "openrouter", "pollinations"]


def test_first_success_wins_and_errors_fall_through(monkeypatch):
    async def boom(*_a):
        raise TimeoutError

    async def ok(*_a):
        return PNG

    async def never(*_a):
        raise AssertionError("не должен вызываться")

    monkeypatch.setattr(cover, "_gemini", boom)
    monkeypatch.setattr(cover, "_openrouter", ok)
    monkeypatch.setattr(cover, "_pollinations", never)
    _providers(monkeypatch, ["gemini", "openrouter"])
    assert _run(cover.generate_free_image("scene")).startswith(b"\xff\xd8")


def test_gemini_and_openrouter_answers_are_parsed(monkeypatch):
    b64 = base64.b64encode(PNG).decode()
    answers = {
        "generateContent": {"candidates": [{"content": {"parts": [{"text": "ok"}, {"inlineData": {"data": b64}}]}}]},
        "chat/completions": {"choices": [{"message": {"images": [{"image_url": {"url": "data:image/png;base64," + b64}}]}}]},
    }
    sent = []

    async def post(url, body, headers):
        sent.append((url, headers))
        return next(v for k, v in answers.items() if k in url)

    monkeypatch.setattr(cover, "_post_json", post)
    prov = SimpleNamespace(api_key="KEY", base_url="https://g.invalid/v1beta/openai/")
    assert _run(cover._gemini(prov, "scene")) == PNG
    assert sent[0][0] == f"https://g.invalid/v1beta/models/{cover.GEMINI_FREE_MODELS[0]}:generateContent"
    # Ключ — заголовком, не в адресе (адреса попадают в логи).
    assert "KEY" not in sent[0][0] and sent[0][1] == {"x-goog-api-key": "KEY"}
    assert _run(cover._openrouter(SimpleNamespace(api_key="K", base_url="https://o.invalid/api/v1"), "s")) == PNG
    assert all(m.endswith(":free") for m in cover.OPENROUTER_FREE_MODELS)


def test_non_image_answer_is_rejected(monkeypatch):
    async def post(*_a):
        return {"candidates": [{"content": {"parts": [{"inlineData": {"data": base64.b64encode(b"<html>").decode()}}]}}]}

    monkeypatch.setattr(cover, "_post_json", post)
    assert _run(cover._gemini(SimpleNamespace(api_key="k", base_url="https://g.invalid/"), "s")) is None


def _com(**settings):
    return {"id": 1, "owner_id": 77, "title": "Клуб", "config": {}, "ai_settings": settings}


def test_make_cover_stores_and_returns_public_link(monkeypatch):
    from services import media_uploads as mu
    stored = {}

    async def prompt(*_a):
        return "a calm city at dawn"

    async def image(p):
        assert p == "a calm city at dawn"
        return PNG

    async def store(pool, owner_id, blob):
        stored.update(owner=owner_id, blob=blob)
        return {"token": "t" * 32, "mime": "image/png", "size": len(blob)}

    monkeypatch.setattr(cover, "scene_prompt", prompt)
    monkeypatch.setattr(cover, "generate_free_image", image)
    monkeypatch.setattr(cover, "public_base", lambda: "https://infragram.example")
    monkeypatch.setattr(mu, "store", store)
    assert _run(cover.make_cover(None, _com(), "T", "B")) == "https://infragram.example/media/u/" + "t" * 32
    assert stored == {"owner": 77, "blob": PNG}


@pytest.mark.parametrize("case", ["off", "no_base", "no_image", "crash"])
def test_make_cover_fails_open(monkeypatch, case):
    async def prompt(*_a):
        if case == "crash":
            raise RuntimeError("synthetic")
        return "scene"

    async def image(_p):
        return None

    monkeypatch.setattr(cover, "scene_prompt", prompt)
    monkeypatch.setattr(cover, "generate_free_image", image)
    monkeypatch.setattr(cover, "public_base", lambda: "" if case == "no_base" else "https://x.example")
    com = _com(cover_images=case != "off")
    assert _run(cover.make_cover(None, com, "T", "B")) == ""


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
