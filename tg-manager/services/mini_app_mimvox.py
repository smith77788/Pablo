"""Legacy authenticated speech route; refuse before reading private input."""
from aiohttp import web

from services import mimvox


def setup_routes(app: web.Application, pool) -> None:
    from services.mini_app_api import _err, _get_uid, _json_resp

    client = mimvox.Client()

    async def mimvox_overview(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Требуется вход в Infragram", 401)
        return _json_resp(await client.overview(uid))

    async def mimvox_speech(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Требуется вход в Infragram", 401)
        return _err(mimvox.PRIVACY_BLOCKED, 503)

    app.router.add_get("/api/miniapp/mimvox", mimvox_overview)
    app.router.add_post("/api/miniapp/mimvox/speech", mimvox_speech)
