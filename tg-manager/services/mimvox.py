"""Общий клиент локальной озвучки: только разрешённые владельцу голоса.

Не предоставляет универсальный RPC, загрузку образцов и обучение. Сервер и
привязки голосов задаёт оператор; пользователь не может менять адрес запроса.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

import aiohttp

MAX_CHARS = 4096
MAX_AUDIO = 20 * 1024 * 1024
_JSON_LIMIT = 512 * 1024
FORMATS = {"mp3": "audio/mpeg", "wav": "audio/wav", "opus": "audio/ogg"}
PRIVATE_SYNTHESIS_MESSAGE = "Подтверждённая локальная озвучка недоступна; внешняя передача текста запрещена"


def local_synthesis_available() -> bool:
    """No verified local synthesis model is registered.

    An operator endpoint, loopback address, successful health check or token
    does not attest to local model processing or data residency.
    """
    return False


def private_synthesis_ready() -> bool:
    try:
        return local_synthesis_available() is True
    except Exception:
        return False


class MimvoxError(ValueError):
    """Безопасное сообщение для пользователя без текста ответа провайдера."""

    def __init__(self, message: str, status: int = 400, *, privacy_blocked: bool = False):
        super().__init__(message)
        self.status = status
        self.privacy_blocked = privacy_blocked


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


async def _body(response, limit: int) -> bytes:
    if response.status != 200:
        if response.status == 409:
            raise MimvoxError("Сервер озвучки занят. Повторите позже", 409)
        if response.status in (401, 403):
            raise MimvoxError("Сервер озвучки отклонил подключение. Проверьте настройку токена", 502)
        raise MimvoxError("Сервер озвучки пока не может выполнить запрос", 502)
    result = bytearray()
    async for chunk in response.content.iter_chunked(65536):
        result.extend(chunk)
        if len(result) > limit:
                raise MimvoxError("Ответ сервера озвучки превышает допустимый размер", 502)
    return bytes(result)


class Client:
    """Один экземпляр на приложение; занятый генератор не накапливает очередь."""

    def __init__(self):
        self._generating = asyncio.Lock()

    async def _get_json(self, session, config, path):
        async with session.get(config.base + path, allow_redirects=False) as response:
            raw = await _body(response, _JSON_LIMIT)
        try:
            data = json.loads(raw)
        except (ValueError, UnicodeError) as exc:
            raise MimvoxError("Сервер озвучки вернул некорректный ответ") from exc
        if not isinstance(data, dict):
            raise MimvoxError("Сервер озвучки вернул некорректный ответ")
        return data

    async def overview(self, owner_id: int) -> dict:
        if not private_synthesis_ready():
            # Configuration has not been inspected; unknown is not disabled.
            return {"configured": None, "enabled": None, "ready": False,
                    "voices": [], "max_chars": MAX_CHARS, "privacy_blocked": True,
                    "message": PRIVATE_SYNTHESIS_MESSAGE}
        config = settings()
        result = {"configured": bool(config.base), "enabled": config.enabled,
                  "ready": False, "voices": [], "max_chars": MAX_CHARS,
                  "message": "Сервер Mimvox не подключён. Обратитесь к администратору"}
        if not config.enabled:
            result["message"] = "Озвучка Mimvox выключена администратором"
            return result
        if not config.base:
            return result
        allowed = config.voices_for(owner_id)
        if not allowed:
            result["message"] = "Для вас пока не назначены голоса Mimvox. Обратитесь к администратору"
            return result
        try:
            async with aiohttp.ClientSession(headers={"Authorization": "Bearer " + config.token},
                    timeout=aiohttp.ClientTimeout(total=20, connect=5)) as session:
                health = await self._get_json(session, config, "/health")
                voices = await self._get_json(session, config, "/v1/audio/voices")
            rows = voices.get("voices")
            if not isinstance(rows, list):
                raise MimvoxError("Сервер озвучки вернул некорректный список голосов")
            result["voices"] = [{"id": row["id"], "name": str(row.get("name") or "Голос")[:80],
                                 "language": str(row.get("language") or "")[:20]}
                                for row in rows if isinstance(row, dict) and row.get("id") in allowed]
            engine = health.get("engine")
            models = engine.get("models") if isinstance(engine, dict) else None
            result["ready"] = (health.get("status") == "ok" and isinstance(models, dict)
                               and models.get("tts") == "ready" and bool(result["voices"]))
            result["message"] = "Озвучка готова" if result["ready"] else "Голоса или модель озвучки пока не готовы"
        except (aiohttp.ClientError, asyncio.TimeoutError):
            result["message"] = "Нет связи с сервером озвучки. Повторите проверку позже"
        except MimvoxError as exc:
            result["message"] = str(exc)
        return result

    async def speech(self, owner_id: int, data: dict) -> tuple[bytes, str]:
        text, voice = data.get("text"), data.get("voice")
        fmt, language = data.get("format", "mp3"), data.get("language", "")
        if data.get("consent") is not True:
            raise MimvoxError("Подтвердите право использовать выбранный голос")
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_CHARS:
            raise MimvoxError("Введите текст длиной от 1 до 4096 символов")
        if not isinstance(voice, str) or not voice.strip() or len(voice) > 200:
            raise MimvoxError("Выберите доступный голос")
        if not isinstance(fmt, str) or fmt not in FORMATS:
            raise MimvoxError("Выберите формат MP3, WAV или Opus")
        if not isinstance(language, str) or (language and not re.fullmatch(r"[a-z]{2,3}(?:-[A-Za-z]{2,4})?", language)):
            raise MimvoxError("Неверный язык озвучки")
        # Validate the request before checking availability. A disconnected
        # provider must not turn the same invalid input into a server error.
        if not private_synthesis_ready():
            raise MimvoxError(PRIVATE_SYNTHESIS_MESSAGE, 422, privacy_blocked=True)
        config = settings()
        if not config.enabled or not config.base:
            raise MimvoxError("Озвучка Mimvox не подключена", 503)
        if voice not in config.voices_for(owner_id):
            raise MimvoxError("Выбранный голос вам недоступен")
        if self._generating.locked():
            raise MimvoxError("Озвучка уже выполняется. Дождитесь завершения", 409)
        async with self._generating:
            payload = {"model": "mimvox", "input": text.strip(), "voice": voice,
                       "response_format": fmt}
            if language:
                payload["language"] = language
            try:
                async with aiohttp.ClientSession(headers={"Authorization": "Bearer " + config.token},
                        timeout=aiohttp.ClientTimeout(total=180, connect=5)) as session:
                    async with session.post(config.base + "/v1/audio/speech", json=payload,
                                            allow_redirects=False) as response:
                        raw = await _body(response, MAX_AUDIO)
                        mime = response.headers.get("Content-Type", "").split(";", 1)[0].lower()
                        if mime != FORMATS[fmt] and not (fmt == "wav" and mime == "audio/x-wav"):
                            raise MimvoxError("Сервер озвучки вернул неподдерживаемый формат", 502)
                if not raw:
                    raise MimvoxError("Сервер озвучки вернул пустую запись", 502)
                return raw, FORMATS[fmt]
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                # Повтор не автоматический: у upstream нет ключей идемпотентности.
                raise MimvoxError("Связь с сервером озвучки прервалась. Проверьте результат перед повтором", 503) from exc
