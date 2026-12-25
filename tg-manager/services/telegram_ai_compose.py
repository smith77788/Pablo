"""Legacy Telegram AI compose routes, unavailable under the private-data policy.

Telegram-native inference is still external inference. Private draft text must
not reach a Telegram RPC, SDK discovery or a personal session. Preserve the
route for stale Mini App clients without reading a draft or conversation.
"""
from __future__ import annotations


PRIVACY_BLOCKED = 'Telegram ИИ недоступен: локальная модель не подключена. Внешняя передача запрещена.'


class ComposeError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


async def preview(pool, owner_id: int, body: dict) -> dict:
    """Keep the service boundary closed even if called outside HTTP."""
    raise ComposeError(PRIVACY_BLOCKED, 503)


async def handle(request, pool, *, vault: bool):
    from services.mini_app_api import _err, _get_uid
    uid = _get_uid(request)
    if not uid:
        return _err('Требуется авторизация', 401)
    if request.query.get('owner_id', str(uid)) != str(uid):
        return _err('Telegram ИИ доступен только владельцу своего хранилища', 403)
    # Do not parse an opaque draft or reveal whether a peer is in the archive.
    return _err(PRIVACY_BLOCKED, 503)
