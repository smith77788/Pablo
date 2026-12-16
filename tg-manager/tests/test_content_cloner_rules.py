"""Клонер с правилами (R9): правки применяются к тексту и подписи при копировании.

Клиент Telegram — подмена; проверяем, что уходит в send_message/send_file.
"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from services import content_cloner_engine as cce

ACC = {"id": 5, "proxy_url": "", "proxy_id": None, "cf_relay_url": ""}


class MessageEntityTextUrl:
    def __init__(self, offset, length, url):
        self.offset, self.length, self.url = offset, length, url


def _msg(text, entities=None, media=None):
    return MagicMock(message=text, entities=entities, media=media)


def _client(messages):
    client = MagicMock()
    client.connect = AsyncMock()
    client.is_user_authorized = AsyncMock(return_value=True)
    client.get_entity = AsyncMock(side_effect=[MagicMock(id=1), MagicMock(id=2)])
    client.get_messages = AsyncMock(side_effect=messages)
    client.download_media = AsyncMock(return_value=b"bytes")
    client.send_message = AsyncMock()
    client.send_file = AsyncMock()
    client.forward_messages = AsyncMock()
    client.disconnect = AsyncMock()
    return client


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    async def _fake(sec):
        return None
    monkeypatch.setattr(cce.asyncio, "sleep", _fake)


def _clone(client, msg_ids, mode="copy", **kw):
    with patch.object(cce, "_make_client", return_value=client):
        return asyncio.run(cce.clone_to_channel(
            "sess", ACC, source_ref="@src", target_ref="@dst",
            msg_ids=msg_ids, mode=mode, **kw))


def test_copy_applies_replacements_links_and_topic():
    hidden = MessageEntityTextUrl(offset=0, length=6, url="https://old.example")
    client = _client([
        _msg("Купить у Старый бренд: https://old.example/x", [hidden]),
        _msg("Фото от Старый бренд", media=object()),
    ])
    res = _clone(client, [10, 11], rules={
        "replace": [["Старый бренд", "Нас"]],
        "link": "https://my.example",
        "topic_id": 42,
    })
    assert res["ok"] == 2 and res["fail"] == 0 and res["skipped"] == 0
    sent = client.send_message.await_args.kwargs
    assert sent["message"] == "Купить у Нас: https://my.example"
    assert sent["formatting_entities"][0].url == "https://my.example"
    assert sent["reply_to"] == 42
    media = client.send_file.await_args.kwargs
    assert media["caption"] == "Фото от Нас" and media["reply_to"] == 42
    assert hidden.url == "https://old.example"  # пост-источник не трогаем


def test_posts_with_links_are_skipped_and_counted():
    client = _client([_msg("Реклама www.example.org"), _msg("Обычный пост")])
    res = _clone(client, [1, 2], rules={"skip_links": True})
    assert res == {**res, "ok": 1, "fail": 0, "skipped": 1}
    assert client.send_message.await_count == 1
    assert client.send_message.await_args.kwargs["message"] == "Обычный пост"


def test_translation_uses_the_given_translator():
    async def translate(text, lang):
        return f"[{lang}] {text}"

    client = _client([_msg("Привет")])
    res = _clone(client, [1], rules={"translate_to": "en"}, translate=translate)
    assert res["ok"] == 1
    assert client.send_message.await_args.kwargs["message"] == "[en] Привет"


def test_failed_translation_fails_only_that_post():
    calls = []

    async def translate(text, lang):
        calls.append(text)
        return "" if text == "первый" else "second"

    client = _client([_msg("первый"), _msg("второй")])
    res = _clone(client, [1, 2], rules={"translate_to": "en"}, translate=translate)
    assert res["ok"] == 1 and res["fail"] == 1
    assert "не получен" in res["errors"][0]
    assert client.send_message.await_args.kwargs["message"] == "second"


def test_rules_are_refused_for_forwarding():
    client = _client([])
    res = _clone(client, [1, 2], mode="forward", rules={"replace": [["a", "b"]]})
    assert res["fail"] == 2 and res["ok"] == 0
    assert "только при копировании" in res["errors"][0]
    client.connect.assert_not_called()
    client.forward_messages.assert_not_called()


def test_bad_rules_raise_before_connecting():
    client = _client([])
    with pytest.raises(cce.clone_rules.CloneRulesError):
        _clone(client, [1], rules={"link": "not a link"})
    client.connect.assert_not_called()


def test_without_rules_copy_sends_as_before():
    client = _client([_msg("Как есть")])
    res = _clone(client, [1])
    assert res["ok"] == 1 and res["skipped"] == 0
    kw = client.send_message.await_args.kwargs
    assert kw["message"] == "Как есть" and kw["reply_to"] is None
