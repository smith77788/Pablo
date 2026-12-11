"""Authenticated owner-only Mini App preference handlers (not mounted here)."""
from __future__ import annotations

import json
import logging
from dataclasses import asdict

from aiohttp import web

from services import crm_inbound_outbox

PATH = "/api/miniapp/crm/inbound_notifications"
_MAX_BYTES = 256
log = logging.getLogger(__name__)


def _reply(body: dict, status: int = 200) -> web.Response:
    return web.json_response(body, status=status, headers={"Cache-Control": "no-store"})


def _reject(code: str, status: int) -> web.Response:
    return _reply({"ok": False, "error": code}, status)


def _actor_or_error(request: web.Request) -> tuple[int | None, web.Response | None]:
    from services.mini_app_api import _get_uid

    # The common verifier supports path tickets for other GET endpoints.
    # Check the transport before invoking it; this endpoint needs no URL credential.
    auth = request.headers.getall("Authorization", [])
    if len(auth) != 1 or not auth[0].startswith("Bearer ") or not auth[0][7:].strip():
        return None, _reject("unauthorized", 401)
    uid = _get_uid(request)
    if type(uid) is not int or not 0 < uid <= 2**63 - 1:
        return None, _reject("unauthorized", 401)
    if request.query_string:
        return None, _reject("query_not_allowed", 400)
    return uid, None


def _no_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


async def _enabled_value(request: web.Request) -> bool | web.Response:
    if request.content_type != "application/json":
        return _reject("json_required", 415)
    length = request.content_length
    if length is not None and length > _MAX_BYTES:
        return _reject("payload_too_large", 413)
    raw = bytearray()
    async for chunk in request.content.iter_chunked(_MAX_BYTES):
        if len(raw) + len(chunk) > _MAX_BYTES:
            return _reject("payload_too_large", 413)
        raw.extend(chunk)
    try:
        body = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_duplicate_keys)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return _reject("invalid_payload", 400)
    if not isinstance(body, dict) or set(body) != {"enabled"} or type(body["enabled"]) is not bool:
        return _reject("invalid_payload", 400)
    return body["enabled"]


def make_handlers(pool):
    """Return GET and POST for PATH; mount via the ordinary Mini App app."""
    async def crm_alert_get(request: web.Request) -> web.Response:
        uid, err = _actor_or_error(request)
        if err is not None:
            return err
        try:
            setting = await crm_inbound_outbox.get_setting(
                pool, owner_id=uid, authenticated_actor_id=uid,
            )
            if setting is None:
                return _reject("settings_unavailable", 503)
            return _reply({"ok": True, **asdict(setting)})
        except Exception as exc:
            log.warning("CRM inbound preference read unavailable (%s)", type(exc).__name__)
            return _reject("settings_unavailable", 503)

    async def crm_alert_post(request: web.Request) -> web.Response:
        uid, err = _actor_or_error(request)
        if err is not None:
            return err
        enabled = await _enabled_value(request)
        if isinstance(enabled, web.Response):
            return enabled
        scope = {"owner_id": uid, "authenticated_actor_id": uid}
        try:
            # Activation must not proceed without readable current policy.
            # Deactivation is attempted even if a pre-read would have failed.
            if enabled and await crm_inbound_outbox.get_setting(pool, **scope) is None:
                return _reject("settings_unavailable", 503)
            if not await crm_inbound_outbox.set_enabled(pool, enabled=enabled, **scope):
                return _reject("settings_unavailable", 503)
            setting = await crm_inbound_outbox.get_setting(pool, **scope)
            if setting is None:
                return _reject("settings_unavailable", 503)
            return _reply({"ok": True, **asdict(setting)})
        except Exception as exc:
            # A read after a successful write can fail. Do not imply the setting
            # is either on or off; the client must ask GET again.
            log.warning("CRM inbound preference update unavailable (%s)", type(exc).__name__)
            return _reject("settings_unavailable", 503)

    return crm_alert_get, crm_alert_post
