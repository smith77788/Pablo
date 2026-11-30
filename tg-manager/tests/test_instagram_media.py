"""Direct с вложениями: подпись событий, шифрование и однократная отправка."""
from __future__ import annotations

from pathlib import Path

import pytest
from services import instagram as ig
from services import instagram_media as media

from tests import test_instagram_postgres as pg_stand
from tests.test_instagram_postgres import _connect, _event

pool = pg_stand.pool


@pytest.mark.parametrize("url", [
    "javascript:alert(1)", "http://scontent.cdninstagram.com/a", "https://cdninstagram.com.evil.test/a",
    "https://user:password@cdninstagram.com/a", "https://cdninstagram.com:444/a",
    "https://127.0.0.1/a", "https://cdninstagram.com\\@evil.test/a", "https://cdninstagram.com/a\n",
    None, [], "data:image/svg+xml,<svg/>",
])
def test_untrusted_webhook_url_never_becomes_clickable(url):
    assert media.safe_media_url(url) == ""


def test_incoming_metadata_is_bounded_and_encrypted(monkeypatch):
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", "media-unit-test")
    items = media.incoming_attachments([
        {"type": "image", "payload": {"url": "https://scontent.cdninstagram.com/a?token=private", "title": "<Клиент>"}},
        {"type": "audio", "payload": {"url": "https://evil.example/a"}},
        {"type": [], "payload": "invalid"},
    ])
    assert items[0]["title"] == "<Клиент>" and items[0]["url"].endswith("token=private")
    assert items[1]["url"] == "" and items[2]["type"] == "file"
    encrypted = media.encode_attachments(items)
    assert encrypted.startswith("ENC:") and "private" not in encrypted
    assert media.decode_attachments(encrypted) == items
    assert len(media.incoming_attachments([{"type": "image"}] * 20)) == 10


@pytest.mark.parametrize("value", [None, [], {"type": []}, {"type": "file", "url": "https://example.org/a"},
                                        {"type": "image", "url": "https://127.0.0.1/private"}])
def test_invalid_outgoing_attachment_is_a_controlled_error(value):
    with pytest.raises(ig.InstagramError):
        media.outgoing_attachment(value)


@pytest.fixture
async def media_pool(pool):
    await pool.execute((Path(__file__).parents[1] / "schema_v393_instagram_media.sql").read_text())
    return pool


@pytest.mark.asyncio
async def test_signed_incoming_media_survives_redelivery_and_is_owner_scoped(media_pool, monkeypatch):
    await _connect(media_pool, monkeypatch)
    payload = _event()
    payload["entry"][0]["messaging"][0]["message"] = {
        "mid": "media-incoming", "attachments": [
            {"type": "image", "payload": {"url": "https://lookaside.fbsbx.com/photo.jpg?sig=private"}},
            {"type": "audio", "payload": {"url": "https://evil.example/private"}},
        ]}
    assert await ig.ingest_webhook(media_pool, payload) == 1
    assert await ig.ingest_webhook(media_pool, payload) == 0
    thread = (await ig.list_threads(media_pool, 42))[0]
    messages = await ig.list_messages(media_pool, 42, thread["id"])
    assert len(messages) == 1 and len(messages[0]["attachments"]) == 2
    assert messages[0]["attachments"][0]["url"].endswith("sig=private")
    assert messages[0]["attachments"][1]["url"] == ""
    stored = await media_pool.fetchval("SELECT media_enc FROM instagram_messages")
    assert stored.startswith("ENC:") and "private" not in stored
    assert "media_enc" not in messages[0]
    with pytest.raises(ig.InstagramError):
        await ig.list_messages(media_pool, 43, thread["id"])


@pytest.mark.asyncio
async def test_outgoing_attachment_replay_is_stable_and_never_resends(media_pool, monkeypatch):
    from services import security

    await _connect(media_pool, monkeypatch)
    await ig.ingest_webhook(media_pool, _event())
    thread = (await ig.list_threads(media_pool, 42))[0]
    checks, sends = [], []

    async def public(url):
        checks.append(url)
        return True

    async def graph(method, path, token, **kwargs):
        sends.append(kwargs["data"])
        return {"message_id": "media-sent"}

    monkeypatch.setattr(security, "resolve_url_is_public", public)
    monkeypatch.setattr(ig, "_graph", graph)
    attachment = {"type": "image", "url": "https://media.example.org/photo.jpg"}
    sent = await ig.send_reply(media_pool, 42, thread["id"], "", "media-request-001", attachment=attachment)
    assert sent["status"] == "sent" and sent["attachments"][0]["url"] == attachment["url"]
    assert sends[0]["message"] == {"attachment": {"type": "image", "payload": {"url": attachment["url"]}}}
    await media_pool.execute("UPDATE instagram_threads SET last_incoming_at=now()-interval '2 days'")
    repeated = await ig.send_reply(media_pool, 42, thread["id"], "", "media-request-001", attachment=attachment)
    assert repeated["id"] == sent["id"] and len(sends) == len(checks) == 1
    with pytest.raises(ig.InstagramError, match="другого вложения"):
        await ig.send_reply(media_pool, 42, thread["id"], "", "media-request-001",
                            attachment={"type": "image", "url": "https://media.example.org/other.jpg"})
    with pytest.raises(ig.InstagramError, match="отдельными"):
        await ig.send_reply(media_pool, 42, thread["id"], "Подпись", "media-request-002", attachment=attachment)


@pytest.mark.asyncio
async def test_private_dns_never_creates_a_send_intent(media_pool, monkeypatch):
    from services import security

    await _connect(media_pool, monkeypatch)
    await ig.ingest_webhook(media_pool, _event())
    thread = (await ig.list_threads(media_pool, 42))[0]

    async def private(_):
        return False

    monkeypatch.setattr(security, "resolve_url_is_public", private)
    with pytest.raises(ig.InstagramError, match="недоступна публично"):
        await ig.send_reply(media_pool, 42, thread["id"], "", "media-request-003",
                            attachment={"type": "video", "url": "https://private.example.org/a.mp4"})
    assert await media_pool.fetchval("SELECT count(*) FROM instagram_messages WHERE direction='outgoing'") == 0
