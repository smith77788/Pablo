"""Mimvox compatibility boundary: configuration is not verified local inference."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from urllib.parse import urlsplit


MAX_CHARS = 4096
MAX_AUDIO = 20 * 1024 * 1024
FORMATS = {"mp3": "audio/mpeg", "wav": "audio/wav", "opus": "audio/ogg"}


class MimvoxError(ValueError):
    """Безопасное сообщение для пользователя без текста ответа провайдера."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Settings:
    enabled: bool
    base: str
    token: str
    owners: dict

    def voices_for(self, owner_id: int) -> tuple[str, ...]:
        values = self.owners.get(str(owner_id), [])
        if not isinstance(values, list):
            return ()
        return tuple(v for v in values if isinstance(v, str) and 0 < len(v) <= 200)


def settings() -> Settings:
    base = os.getenv("MIMVOX_BASE_URL", "").strip().rstrip("/")
    token = os.getenv("MIMVOX_API_TOKEN", "").strip()
    try:
        owners = json.loads(os.getenv("MIMVOX_VOICES_BY_OWNER", "{}"))
        if not isinstance(owners, dict):
            raise ValueError
        parsed = urlsplit(base)
        if parsed.port is not None and not 1 <= parsed.port <= 65535:
            raise ValueError
        if (parsed.scheme not in ("https", "http") or not parsed.hostname
                or parsed.username or parsed.password or parsed.query or parsed.fragment
                or parsed.path not in ("", "/") or not token
                or any(ord(c) < 32 for c in base + token)
                or (parsed.scheme == "http" and parsed.hostname not in ("127.0.0.1", "::1", "localhost"))):
            base = ""
    except (ValueError, TypeError):
        owners, base = {}, ""
    return Settings(os.getenv("MIMVOX_ENABLED", "").lower() in ("1", "true", "yes"), base, token, owners)


PRIVACY_BLOCKED = "Озвучка Mimvox недоступна: локальная обработка не подтверждена. Внешняя передача запрещена."


class Client:
    """No transport until a verifiably isolated local inference path exists."""

    async def overview(self, owner_id: int) -> dict:
        # Unknown configuration is not a claim that the provider is absent.
        return {"configured": None, "enabled": None, "ready": False,
                "privacy_blocked": True, "voices": [], "max_chars": MAX_CHARS,
                "message": PRIVACY_BLOCKED}

    async def speech(self, owner_id: int, data: dict) -> tuple[bytes, str]:
        raise MimvoxError(PRIVACY_BLOCKED, 503)
