"""Кликабельные ссылки и @упоминания в сообщениях, которые шлют аккаунты флота.

Баг 25.12.2026: владелец отправил через Infragram приглашение со ссылкой
`https://t.me/+…` и `@MEXAHI3MBOT` — превью ссылки пришло, а сама ссылка и
упоминание были простым текстом. Официальные клиенты Telegram сами размечают
ссылки и упоминания перед отправкой (сущности url/mention), сервер MTProto
этого не делает. Telethon при разметке markdown/HTML отдаёт только то, что
размечено явно, поэтому голая ссылка уходила без сущности и у получателя не
нажималась.

Здесь разбор текста Telethon дополняется теми же сущностями, что ставит
официальный клиент: url для http(s)://, tg:// и t.me/…, mention для @username.
Места, уже занятые ссылкой, упоминанием или кодом, не трогаются.
"""
from __future__ import annotations

import re

_URL = re.compile(r"(?<![\w/@.])(?:https?://|tg://|t\.me/|telegram\.me/)[^\s<>\"'«»]+", re.I)
_MENTION = re.compile(r"(?<![\w@/.])@[A-Za-z][A-Za-z0-9_]{3,31}(?![\w@])")
_TRAIL = ".,;:!?)]}…"


def _u16(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


_BUSY = ("MessageEntityUrl", "MessageEntityTextUrl", "MessageEntityMention", "MessageEntityMentionName",
         "InputMessageEntityMentionName", "MessageEntityCode", "MessageEntityPre", "MessageEntityEmail",
         "MessageEntityCustomEmoji")


def spans(text: str, busy: list[tuple[int, int]]) -> list[tuple[int, int, str]]:
    """(смещение, длина, "url"|"mention") в UTF-16 для голых ссылок и @ников,
    не пересекающихся с занятыми местами `busy` [(начало, конец)]."""
    taken = list(busy)
    found: list[tuple[int, int, str]] = []
    for rx, kind in ((_URL, "url"), (_MENTION, "mention")):
        for m in rx.finditer(text or ""):
            s, e = m.start(), m.end()
            if kind == "url":
                while e > s and text[e - 1] in _TRAIL:
                    e -= 1
            off, ln = _u16(text[:s]), _u16(text[s:e])
            if ln < 2 or any(off < b and a < off + ln for a, b in taken):
                continue
            taken.append((off, off + ln))
            found.append((off, ln, kind))
    return sorted(found)


def wrap(original, types):
    """Обёртка над MessageParseMethods._parse_message_text: к разметке
    добавляются сущности url/mention (`types` — telethon.tl.types)."""
    make = {"url": types.MessageEntityUrl, "mention": types.MessageEntityMention}

    async def _parse_message_text(self, message, parse_mode):
        text, entities = await original(self, message, parse_mode)
        if isinstance(text, str) and text:
            entities = list(entities or [])
            busy = [(e.offset, e.offset + e.length) for e in entities if type(e).__name__ in _BUSY]
            extra = [make[k](offset=o, length=n) for o, n, k in spans(text, busy)]
            if extra:
                entities = sorted([*entities, *extra], key=lambda e: e.offset)
        return text, entities

    _parse_message_text._infragram_links = True
    return _parse_message_text


def install() -> None:
    """Подмешать сущности ссылок в разбор текста всех клиентов Telethon.
    Идемпотентно; без Telethon — ничего не делает."""
    try:
        from telethon.client.messageparse import MessageParseMethods
        from telethon.tl import types
    except ImportError:
        return
    current = MessageParseMethods._parse_message_text
    if not getattr(current, "_infragram_links", False):
        MessageParseMethods._parse_message_text = wrap(current, types)
