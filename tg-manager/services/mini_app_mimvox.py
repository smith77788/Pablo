"""Авторизованный предпросмотр озвучки; публикация остаётся явным действием."""
from aiohttp import web

from services import mimvox


def setup_routes(app: web.Application, pool) -> None:
    from services.mini_app_api import _err, _get_uid, _json_resp, _owner_ru, bad_body_response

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
        try:
            data = await request.json()
        except Exception as exc:
            bad = bad_body_response(request, exc)
            if bad is not None:
                return bad
            return _err("Не удалось прочитать параметры озвучки", 400)
        if not isinstance(data, dict):
            return _err("Неверные параметры озвучки", 400)
        try:
            audio, mime = await client.speech(uid, data)
        except mimvox.MimvoxError as exc:
            if exc.privacy_blocked:
                # This is a protocol refusal, not a provider error. Never echo
                # an exception or let it choose the status, even on future call paths.
                return _json_resp({"ok": False, "privacy_blocked": True,
                                   "error": _owner_ru(mimvox.PRIVATE_SYNTHESIS_MESSAGE, quiet=True)}, 422)
            return _err(str(exc), exc.status)
        return web.Response(body=audio, content_type=mime, headers={
            "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
            "Content-Disposition": 'attachment; filename="infragram-voice.' + data.get("format", "mp3") + '"',
        })

    app.router.add_get("/api/miniapp/mimvox", mimvox_overview)
    app.router.add_post("/api/miniapp/mimvox/speech", mimvox_speech)
