"""Photo handling keeps private attachments inside the local boundary."""
from __future__ import annotations

import asyncio

from services import ai_gateway as ag
from services import chat_warmup as cw


class MessageMediaPhoto:       # имя класса — как у Telethon
    pass


class _Msg:
    def __init__(self, mid, text="", photo=False):
        self.id, self.message = mid, text
        self.media = MessageMediaPhoto() if photo else None


class _Client:
    def __init__(self):
        self.downloads = 0

    async def download_media(self, msg, file=None):
        self.downloads += 1
        return b"\xff\xd8\xff" + b"0" * 64


def _run(c):
    return asyncio.new_event_loop().run_until_complete(c)


def test_media_type_and_vision_models_are_recognised():
    assert ag.image_media_type(b"\xff\xd8\xff\xe0") == "image/jpeg"
    assert ag.image_media_type(b"\x89PNG\r\n\x1a\n...") == "image/png"
    assert ag.image_media_type(b"hello") == ""
    assert ag.vision_capable("gemini-2.0-flash") and ag.vision_capable("gpt-4o-mini")
    assert not ag.vision_capable("llama-3.1-8b-instant")


def test_photo_line_reads_like_a_chat_message():
    assert cw.photo_line("график биткоина растёт", "гляньте") == "[фото: график биткоина растёт] гляньте"
    assert cw.photo_line("", "просто подпись") == "просто подпись"


def test_new_photo_keeps_caption_without_download_or_vision(monkeypatch):
    seen = []
    async def describe(*a, **kw):
        seen.append(a)
        return ag.AiReply(text="synthetic")
    monkeypatch.setattr(ag, "describe_image", describe)
    raw = [_Msg(11, "подпись", photo=True)]
    recent = [{"id": 11, "sender_id": 5, "text": "подпись", "is_fleet": False}]
    client = _Client()
    for _ in range(2):
        assert not _run(cw.see_photo(client, raw, recent, last_seen=9, chat_key="@c", owner_id=7))
    assert recent == [{"id": 11, "sender_id": 5, "text": "подпись", "is_fleet": False}]
    assert client.downloads == 0 and not seen


def test_old_or_fleet_photos_are_not_looked_at(monkeypatch):
    seen = []
    async def describe(*a, **kw):
        seen.append(a)
        return ag.AiReply()
    monkeypatch.setattr(ag, "describe_image", describe)
    raw = [_Msg(5, photo=True), _Msg(6, photo=True)]
    recent = [{"id": 5, "text": "", "is_fleet": False},
              {"id": 6, "text": "", "is_fleet": True}]
    client = _Client()
    assert not _run(cw.see_photo(client, raw, recent, last_seen=5, chat_key="@c", owner_id=1))
    assert client.downloads == 0 and not seen


def test_vision_unavailable_preserves_empty_caption(monkeypatch):
    seen = []
    async def describe(*a, **kw):
        seen.append(a)
        return ag.AiReply()
    monkeypatch.setattr(ag, "describe_image", describe)
    recent = [{"id": 3, "text": "", "is_fleet": False}]
    client = _Client()
    assert not _run(cw.see_photo(client, [_Msg(3, photo=True)], recent, last_seen=0,
                                 chat_key="@c", owner_id=1))
    assert recent[0]["text"] == "" and client.downloads == 0 and not seen


def test_describe_image_refuses_non_images_without_calling_anyone():
    r = _run(ag.describe_image(b"not an image", owner_id=None))
    assert r.text is None and r.errors


def test_the_turn_looks_at_photos_before_planning():
    import inspect
    src = inspect.getsource(cw._process_session)
    assert src.index("await see_photo(") < src.index("plan = plan_turn(")


def test_claude_gets_the_image_as_an_image_block(monkeypatch):
    from services import ai_claude
    sent = {}

    class _M:
        stop_reason = "end_turn"
        usage = None

    class _Cl:
        class messages:
            @staticmethod
            async def create(**kw):
                sent.update(kw)
                return _M()
    monkeypatch.setattr(ai_claude, "enabled", lambda: True)
    monkeypatch.setattr(ai_claude, "_make_client", lambda t: _Cl())
    monkeypatch.setattr(ai_claude, "_extract_text", lambda m: "кот на клавиатуре")
    text, usage = _run(ai_claude.describe_image("sys", "QUJD", "image/png", "Опиши"))
    assert text == "кот на клавиатуре"
    block = sent["messages"][0]["content"][0]
    assert block["type"] == "image" and block["source"]["media_type"] == "image/png"
