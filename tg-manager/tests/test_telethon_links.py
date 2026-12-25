"""Ссылки и @ники в сообщениях аккаунтов флота кликабельны.

Баг 25.12.2026: приглашение «https://t.me/+…» и «@MEXAHI3MBOT», отправленное
через Infragram, пришло простым текстом: Telethon не ставит сущности
url/mention, а сервер MTProto их сам не добавляет (это делает клиент)."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from services import telethon_links as tl

TEXT = ("https://t.me/+_2tiiy86v5dkNjBi\nСобирается первый состав «Infragram Society»: свободно 25 мест.\n"
        "Первая в мире Telegram OS - @MEXAHI3MBOT")


def _cut(text, off, ln):
    raw = text.encode("utf-16-le")
    return raw[off * 2:(off + ln) * 2].decode("utf-16-le")


def test_bare_link_and_mention_become_entities():
    assert [(k, _cut(TEXT, o, n)) for o, n, k in tl.spans(TEXT, [])] == [
        ("url", "https://t.me/+_2tiiy86v5dkNjBi"), ("mention", "@MEXAHI3MBOT")]


def test_offsets_count_utf16_and_skip_marked_and_punctuation():
    text = "🔥 Заходи: https://example.com/a?b=1. Почта a@mail.ru, код @not_me"
    at = len(text[:text.index("@not_me")].encode("utf-16-le")) // 2
    got = [(k, _cut(text, o, n)) for o, n, k in tl.spans(text, [(at, at + 7)])]
    assert got == [("url", "https://example.com/a?b=1")]


class _E(SimpleNamespace):
    """Сущность Telethon в тесте: важны имя класса, offset и length."""


Url = type("MessageEntityUrl", (_E,), {})
Mention = type("MessageEntityMention", (_E,), {})
Bold = type("MessageEntityBold", (_E,), {})
TextUrl = type("MessageEntityTextUrl", (_E,), {})


def test_every_telethon_send_gets_the_entities():
    """Обёртка над разбором Telethon: и без разметки, и поверх HTML."""
    async def original(_self, message, parse_mode):
        if parse_mode == "html":
            return "Жми https://t.me/x и тут", [Bold(offset=0, length=3), TextUrl(offset=21, length=3)]
        return message, []

    parse = tl.wrap(original, SimpleNamespace(MessageEntityUrl=Url, MessageEntityMention=Mention))
    t1, e1 = asyncio.run(parse(None, TEXT, ()))
    assert t1 == TEXT and [type(e).__name__ for e in e1] == ["MessageEntityUrl", "MessageEntityMention"]
    _t2, e2 = asyncio.run(parse(None, "x", "html"))
    assert [(type(e).__name__, e.offset) for e in e2] == [
        ("MessageEntityBold", 0), ("MessageEntityUrl", 4), ("MessageEntityTextUrl", 21)]


def test_fleet_client_factory_installs_it():
    src = open("services/account_manager.py", encoding="utf-8").read()
    assert "telethon_links.install()" in src
