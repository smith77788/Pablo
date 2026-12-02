"""Telegram rich-message payloads, including the Bot API 10.5 quote migration.

Source: https://core.telegram.org/bots/api/types/inputrichmessage
and https://core.telegram.org/bots/api/types/inputrichblockexpandableblockquotation.
No message content is logged. Unknown format metadata is retained for forwards
compatibility; the server remains the authority for individual block types.
"""

from __future__ import annotations

import math
from typing import Any

MAX_BLOCKS = 500
MAX_DEPTH = 16
MAX_STRING = 1_048_576


def _field(value: Any, key: str) -> Any:
    return value.get(key) if isinstance(value, dict) else getattr(value, key, None)


def incoming_rich_content(value: Any) -> tuple[str | None, dict | None]:
    """Plain searchable projection plus the first downloadable attachment.

    Accept raw Bot API dictionaries and SDK models. Walk only display fields
    from https://core.telegram.org/bots/api#richmessage, never URLs, file IDs,
    callback data or other metadata. Both old quote.text and 10.5 quote.blocks
    are readable. Projection is bounded to 65536 characters, 5000 nodes and
    32 nesting levels. The archive has one attachment slot; other files retain their
    visible labels/captions in this projection. Original rich layout is not kept.
    """
    parts: list[str] = []
    ancestors: set[int] = set()
    remaining, nodes = 65_536, 5000
    first_media = None
    media_fields = {'photo': 'Фото', 'video': 'Видео', 'audio': 'Аудио',
                    'animation': 'Анимация', 'document': 'Документ',
                    'voice_note': 'Голосовое сообщение'}

    def emit(text: str):
        nonlocal remaining
        piece = text[:remaining]
        if piece:
            parts.append(piece)
            remaining -= len(piece)

    def visit(item: Any, depth: int = 0):
        nonlocal nodes, first_media
        if item is None or depth > 32 or nodes <= 0 or remaining <= 0:
            return
        nodes -= 1
        if isinstance(item, str):
            emit(item)
            return
        if isinstance(item, (bool, int, float)):
            return
        identity = id(item)
        if identity in ancestors:
            return
        ancestors.add(identity)
        try:
            if isinstance(item, (list, tuple)):
                for child in item:
                    if nodes <= 0 or remaining <= 0:
                        break
                    visit(child, depth + 1)
                return
            kind = _field(item, 'type')
            if isinstance(kind, str) and kind in media_fields:
                media = _field(item, kind)
                if isinstance(media, (list, tuple)):
                    media = media[-1] if media else None
                if first_media is None and _field(media, 'file_id'):
                    first_media = {
                        'media_type': 'voice' if kind == 'voice_note' else kind,
                        'media_file_id': _field(media, 'file_id'),
                        'media_unique_id': _field(media, 'file_unique_id'),
                        'media_size': _field(media, 'file_size'),
                        'media_mime': _field(media, 'mime_type'),
                        'media_name': _field(media, 'file_name'),
                    }
                emit('[' + media_fields[kind] + ']\n')
            elif kind == 'map':
                emit('[Карта]\n')
            # RichText formatting wraps visible text, and arrays concatenate
            # without spaces ("Це" + bold("на") must remain "Цена").
            for key in ('label', 'summary', 'text', 'alternative_text', 'expression'):
                child = _field(item, key)
                if child is not None:
                    visit(child, depth + 1)
                    if key == 'summary':
                        emit('\n')
                    elif key == 'label':
                        emit(' ')
            button = _field(item, 'button')
            if button is not None:
                visit(_field(button, 'text'), depth + 1)
            for key in ('blocks', 'items'):
                children = _field(item, key)
                if isinstance(children, (list, tuple)):
                    for child in children:
                        if nodes <= 0 or remaining <= 0:
                            break
                        visit(child, depth + 1)
                        emit('\n')
            rows = _field(item, 'cells') or _field(item, 'buttons')
            if isinstance(rows, (list, tuple)):
                for row in rows:
                    if nodes <= 0 or remaining <= 0:
                        break
                    if isinstance(row, (list, tuple)):
                        for cell in row:
                            if nodes <= 0 or remaining <= 0:
                                break
                            visit(cell, depth + 1)
                            emit('\t')
                    emit('\n')
            for key in ('caption', 'credit'):
                child = _field(item, key)
                if child is not None:
                    emit('\n')
                    visit(child, depth + 1)
        finally:
            ancestors.remove(identity)

    visit(value)
    # A nested container may add the same paragraph separator more than once.
    text = '\n'.join(line.rstrip() for line in ''.join(parts).splitlines() if line.strip())
    return text or None, first_media


def incoming_message_text(message: Any) -> str | None:
    """Legacy body/caption keeps priority over a rich-message projection."""
    text = _field(message, 'text') or _field(message, 'caption')
    if isinstance(text, str) and text:
        return text
    return incoming_rich_content(_field(message, 'rich_message'))[0]


def normalize_rich_message(value: dict) -> dict:
    """Return an independent JSON payload; upgrade legacy expandable quotes.

    A legacy quote's RichText becomes one paragraph, retaining formatting and
    credit. Supplying both old text and new blocks is ambiguous and rejected.
    """
    if not isinstance(value, dict):
        raise ValueError("Форматированное сообщение должно быть объектом")  # noqa: TRY004
    if sum(key in value for key in ("html", "markdown", "blocks")) != 1:
        raise ValueError("Выберите один формат: HTML, Markdown или блоки")
    for flag in ("is_rtl", "skip_entity_detection"):
        if flag in value and not isinstance(value[flag], bool):
            raise ValueError("Параметры форматирования должны быть логическими")
    for field in ("html", "markdown"):
        if field in value and (not isinstance(value[field], str) or not value[field]):
            raise ValueError("Текст форматированного сообщения не должен быть пустым")
    if "blocks" in value and (
        not isinstance(value["blocks"], list) or not value["blocks"]
    ):
        raise ValueError("Укажите непустой список блоков")
    if "media" in value and (
        not isinstance(value["media"], list) or len(value["media"]) > 50
    ):
        raise ValueError("В сообщении допускается не более 50 вложений")
    ancestors: set[int] = set()
    block_count = 0

    def copy(item: Any, depth: int = 0, block_depth: int = 0) -> Any:
        nonlocal block_count
        if depth > 64 or block_depth > MAX_DEPTH:
            raise ValueError("Слишком большая вложенность форматирования")
        if isinstance(item, str):
            if len(item) > MAX_STRING:
                raise ValueError("Слишком большое поле сообщения")
            return item
        if item is None or isinstance(item, (bool, int)):
            return item
        if isinstance(item, float):
            if not math.isfinite(item):
                raise ValueError("Недопустимое число в сообщении")
            return item
        if not isinstance(item, (dict, list)):
            raise ValueError("Сообщение содержит неподдерживаемые данные")  # noqa: TRY004
        identity = id(item)
        if identity in ancestors:
            raise ValueError("Обнаружена циклическая структура сообщения")
        ancestors.add(identity)
        try:
            if isinstance(item, list):
                return [copy(child, depth + 1, block_depth) for child in item]
            if any(not isinstance(key, str) for key in item):
                raise ValueError("Названия полей сообщения должны быть строками")
            prepared = dict(item)
            if prepared.get("type") == "expandable_blockquote":
                if "text" in prepared and "blocks" in prepared:
                    raise ValueError(
                        "Цитата не может содержать одновременно текст и блоки"
                    )
                if "text" in prepared:
                    prepared["blocks"] = [
                        {"type": "paragraph", "text": prepared.pop("text")}
                    ]
                if (
                    not isinstance(prepared.get("blocks"), list)
                    or not prepared["blocks"]
                ):
                    raise ValueError("Раскрывающаяся цитата должна содержать блоки")
            out = {}
            for key, child in prepared.items():
                if key == "blocks":
                    if not isinstance(child, list) or any(
                        not isinstance(b, dict) for b in child
                    ):
                        raise ValueError("Блоки должны быть списком объектов")
                    block_count += len(child)
                    if block_count > MAX_BLOCKS:
                        raise ValueError("В сообщении допускается не более 500 блоков")
                    out[key] = copy(child, depth + 1, block_depth + 1)
                else:
                    # Type identifiers are metadata, not displayed text.
                    out[key] = (
                        child
                        if key == "type" and isinstance(child, str)
                        else copy(child, depth + 1, block_depth)
                    )
            return out
        finally:
            ancestors.remove(identity)

    return copy(value)


def method_is_unavailable(response: dict) -> bool:
    """Only a definite unknown-method reply permits an explicit plain fallback."""
    description = str(response.get("description") or "").strip().lower()
    return response.get("error_code") == 404 and (
        description == "not found" or "method not found" in description
    )
