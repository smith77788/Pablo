"""Вложения Direct: проверка адресов и шифрованное хранение метаданных.

Сервер не скачивает вложения по адресам из вебхука. Для просмотра разрешены
только HTTPS-адреса Instagram и CDN Meta; исходящий файл забирает сама Meta.
"""
from __future__ import annotations

import json
from urllib.parse import urlsplit

from services.token_vault import decrypt_token, encrypt_token

_TYPES = frozenset({"image", "video", "audio", "file", "share", "ig_post", "ig_reel", "reel", "story_mention"})
_OUTGOING = frozenset({"image", "video", "audio"})
_CDN = ("cdninstagram.com", "fbcdn.net", "fbsbx.com")


def safe_media_url(value, *, incoming=True):
    if not isinstance(value, str) or not 1 <= len(value) <= 4096:
        return ""
    if value != value.strip() or any(ord(c) < 33 or ord(c) == 127 for c in value) or "\\" in value:
        return ""
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").lower()
        if (parsed.scheme != "https" or not host or parsed.username is not None
                or parsed.password is not None or parsed.port not in (None, 443)):
            return ""
    except ValueError:
        return ""
    if incoming:
        if not (any(host == d or host.endswith("." + d) for d in _CDN)
                or host in ("instagram.com", "www.instagram.com")):
            return ""
    else:
        from services.security import is_safe_public_url

        if not is_safe_public_url(value):
            return ""
    return value


def incoming_attachments(items):
    if not isinstance(items, list):
        return []
    out = []
    for item in items[:10]:
        if not isinstance(item, dict):
            continue
        payload = item.get("payload")
        if not isinstance(payload, dict):
            payload = {}
        kind = item.get("type")
        if not isinstance(kind, str) or kind not in _TYPES:
            kind = "file"
        title = payload.get("title")
        out.append({"type": kind, "url": safe_media_url(payload.get("url")),
                    "title": title[:200] if isinstance(title, str) else ""})
    return out


def outgoing_attachment(value):
    from services.instagram import InstagramError

    if (not isinstance(value, dict) or not isinstance(value.get("type"), str) or value.get("type") not in _OUTGOING
            or not safe_media_url(value.get("url"), incoming=False)):
        raise InstagramError("Для вложения выберите фото, видео или аудио и укажите публичную HTTPS-ссылку без пароля.")
    return {"type": value["type"], "url": value["url"]}


def encode_attachments(items):
    return encrypt_token(json.dumps(items, ensure_ascii=False, sort_keys=True, separators=(",", ":"))) if items else None


def decode_attachments(value, *, outgoing=False):
    if not value:
        return []
    try:
        data = json.loads(decrypt_token(value))
    except (TypeError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    if outgoing:
        return [{"type": r["type"], "url": safe_media_url(r.get("url"), incoming=False), "title": ""}
                for r in data[:1] if isinstance(r, dict) and isinstance(r.get("type"), str) and r.get("type") in _OUTGOING]
    return incoming_attachments([{"type": r.get("type"), "payload": r}
                                 for r in data[:10] if isinstance(r, dict)])
