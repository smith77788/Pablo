"""Авторизованное чтение состояния и явный запуск ограниченного импорта Direct."""
from __future__ import annotations

import logging

from aiohttp import web

log = logging.getLogger(__name__)


def setup_routes(app: web.Application, pool) -> None:
    from services import instagram as ig
    from services import instagram_sync as sync
    from services.mini_app_api import _err, _get_uid, _json_resp, _owner_ru
    from services.mini_app_instagram import _body, _positive_id

    async def instagram_sync(request):
        uid = _get_uid(request)
        if not uid:
            return _err('Войдите в Infragram', 401)
        try:
            data = await _body(request) if request.method == 'POST' else request.query
            account_id = _positive_id(data.get('account_id'), 'Аккаунт')
            accepted = request.method == 'POST'
            if accepted:
                op_id = await sync.submit_sync(pool, uid, account_id, data.get('request_id'))
            status = await sync.sync_status(pool, uid, account_id, op_id=op_id if accepted else None)
            if accepted:
                status.update(accepted=True, op_id=op_id)
            return _json_resp(status)
        except ig.InstagramError as exc:
            return _json_resp({'error': _owner_ru(exc.message), 'uncertain': exc.uncertain}, status=exc.status)
        except ValueError as exc:
            return _err(str(exc), 400)
        except PermissionError as exc:
            return _err(str(exc), 403)
        except Exception as exc:  # noqa: BLE001 — HTTP boundary, credentials never logged
            log.error('Instagram history: %s', type(exc).__name__)
            return _err('Не удалось синхронизировать историю Instagram. Повторите позже.', 500)

    app.router.add_get('/api/miniapp/instagram/sync', instagram_sync)
    app.router.add_post('/api/miniapp/instagram/sync', instagram_sync)
