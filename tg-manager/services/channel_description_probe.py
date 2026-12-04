"""Read-only, fail-closed permission probe for one known bot and channel."""
from __future__ import annotations

import asyncio
import json
import re
from typing import Literal, TypedDict

import aiohttp

# https://core.telegram.org/api/bots/ids — exclude basic/secret chats and monoforums.
_MAX_USER_ID = 0xFFFFFFFFFF
_MAX_CHANNEL_ID = 997_852_516_352
_CHANNEL_OFFSET = 1_000_000_000_000
_TOKEN = re.compile(r"[0-9]{1,13}:[A-Za-z0-9_-]{1,128}", re.ASCII)
_API = "https://api.telegram.org"
_BODY_LIMIT = 64 * 1024


class ProbeResult(TypedDict):
    status: Literal["verified", "denied", "unknown", "rate_limited"]
    reason: str
    description: str | None
    retry_after: int | None


def _result(status: Literal["verified", "denied", "unknown", "rate_limited"], reason: str,
            *, description: str | None = None, retry_after: int | None = None) -> ProbeResult:
    return {"status": status, "reason": reason, "description": description, "retry_after": retry_after}


def _channel_dialog_id(channel_id: int) -> int | None:
    if type(channel_id) is not int:
        return None
    if 1 <= channel_id <= _MAX_CHANNEL_ID:
        return -(_CHANNEL_OFFSET + channel_id)
    if -(_CHANNEL_OFFSET + _MAX_CHANNEL_ID) <= channel_id < -_CHANNEL_OFFSET:
        return channel_id
    return None


async def _json_body(response):
    raw = bytearray()
    async for chunk in response.content.iter_chunked(4096):
        raw.extend(chunk)
        if len(raw) > _BODY_LIMIT:
            return None
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


async def _request(session, token, method, payload):
    # POST with read-only methods avoids aiohttp retrying a disconnected
    # idempotent GET. Never follow redirects with a token-bearing URL.
    async with session.post(f"{_API}/bot{token}/{method}", json=payload, allow_redirects=False) as response:
        if 300 <= response.status < 400:
            return None, _result("unknown", "unexpected_redirect")
        if response.status in (401, 403):
            return None, _result("denied", "api_denied")
        if response.status >= 500:
            return None, _result("unknown", "upstream_unavailable")
        data = await _json_body(response)
        if response.status == 429 or (
            data and data.get("ok") is False and data.get("error_code") == 429
        ):
            params = data.get("parameters") if data else None
            wait = params.get("retry_after") if isinstance(params, dict) else None
            return None, _result("rate_limited", "api_rate_limited",
                                 retry_after=wait if type(wait) is int and 0 < wait <= 2**31-1 else None)
        if response.status != 200 or not data or data.get("ok") is not True:
            return None, _result("unknown", "unexpected_api_response")
        result = data.get("result")
        if not isinstance(result, dict):
            return None, _result("unknown", "unexpected_api_response")
        return result, None


def _identity(obj, expected_id):
    return isinstance(obj, dict) and type(obj.get("id")) is int and obj["id"] == expected_id


async def probe(token: str, bot_id: int, channel_id: int) -> ProbeResult:
    """Check live identity and permissions; never send or change channel data."""
    dialog_id = _channel_dialog_id(channel_id)
    if (not isinstance(token, str) or not _TOKEN.fullmatch(token)
            or type(bot_id) is not int or not 1 <= bot_id <= _MAX_USER_ID or dialog_id is None):
        return _result("denied", "invalid_probe_input")
    try:
        # Total wall-clock budget across all three calls, no environment proxy.
        async with asyncio.timeout(12):
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4), trust_env=False) as session:
                bot, error = await _request(session, token, "getMe", {})
                if error:
                    return error
                if not _identity(bot, bot_id) or bot.get("is_bot") is not True:
                    return _result("denied", "bot_identity_mismatch")
                chat, error = await _request(session, token, "getChat", {"chat_id": dialog_id})
                if error:
                    return error
                if not _identity(chat, dialog_id) or chat.get("type") != "channel":
                    return _result("denied", "channel_identity_mismatch")
                description = chat.get("description", "")
                if not isinstance(description, str) or token in description:
                    return _result("unknown", "invalid_description")
                member, error = await _request(session, token, "getChatMember",
                                               {"chat_id": dialog_id, "user_id": bot_id})
                if error:
                    return error
                user = member.get("user")
                if not _identity(user, bot_id) or user.get("is_bot") is not True:
                    return _result("denied", "member_identity_mismatch")
                status = member.get("status")
                if status == "creator" or (status == "administrator" and member.get("can_change_info") is True):
                    return _result("verified", "channel_rights_verified", description=description)
                if status in ("member", "restricted", "left", "kicked") or (
                    status == "administrator" and member.get("can_change_info") is False
                ):
                    return _result("denied", "change_info_forbidden")
                return _result("unknown", "unexpected_member_response")
    except TimeoutError:
        return _result("unknown", "probe_timeout")
    except (aiohttp.ClientError, OSError, ValueError):
        # Client exceptions/body can include the token-bearing URL; never log them.
        return _result("unknown", "probe_transport_error")
