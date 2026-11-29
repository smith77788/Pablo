"""Owner-scoped primary Telegram devices, separate from Infragram panel logins."""
from __future__ import annotations

import asyncio

from aiohttp import web

from services import owner_telegram_guard as guard


def setup_routes(app: web.Application, pool) -> None:
    from services.mini_app_api import _err, _get_uid, _json_resp, _owner_ru, log

    async def owner_telegram_status(request):
        uid = _get_uid(request)
        if not uid:
            return _err('Unauthorized', 401)
        try:
            result = await asyncio.wait_for(guard.inspect_owner(pool, uid), guard.TIMEOUT_SECONDS)
            return _json_resp({**result})
        except guard.OwnerTelegramError as exc:
            return _json_resp({'error': _owner_ru(str(exc)), 'code': exc.code}, status=exc.status)
        except Exception as exc:  # noqa: BLE001 — transport boundary, no credentials in errors
            log.warning('owner_telegram_status: failed type=%s', type(exc).__name__)
            return _err('Не удалось проверить ваш Telegram. Повторите позже.', 503)

    async def _action(request, *, trust=False):
        uid = _get_uid(request)
        if not uid:
            return _err('Unauthorized', 401)
        try:
            body = await request.json()
            wanted = {'hash', 'trust'} if trust else {'hash'}
            if not isinstance(body, dict) or set(body) != wanted:
                raise ValueError
            if trust and type(body['trust']) is not bool:
                raise ValueError
        except (ValueError, TypeError):
            return _err('Неверный запрос устройства', 400)
        try:
            result = await asyncio.wait_for(guard.change_session(
                pool, uid, body['hash'], **({'trust': body['trust']} if trust else {})), guard.TIMEOUT_SECONDS)
            return _json_resp(result)
        except guard.OwnerTelegramError as exc:
            return _json_resp({'error': _owner_ru(str(exc)), 'code': exc.code}, status=exc.status)
        except Exception as exc:  # noqa: BLE001 — transport boundary, no credentials in errors
            log.warning('owner_telegram_action: failed type=%s', type(exc).__name__)
            return _err('Не удалось изменить состояние устройства. Обновите проверку.', 503)

    async def owner_telegram_close(request):
        return await _action(request)

    async def owner_telegram_trust(request):
        return await _action(request, trust=True)

    app.router.add_get("/api/miniapp/owner/telegram", owner_telegram_status)
    app.router.add_post("/api/miniapp/owner/telegram/session/close", owner_telegram_close)
    app.router.add_post("/api/miniapp/owner/telegram/session/trust", owner_telegram_trust)
