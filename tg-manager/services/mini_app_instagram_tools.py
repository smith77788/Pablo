"""Авторизованный HTTP-вход в локальные инструменты Instagram."""
from __future__ import annotations

import json

from aiohttp import web

from services.instagram_tools import run_tool

MAX_BODY = 128 * 1024


def setup_routes(app: web.Application, pool) -> None:
    from services.mini_app_api import _err, _get_uid, _json_resp

    async def instagram_tools(request: web.Request) -> web.Response:
        if not _get_uid(request):
            return _err("Войдите в Infragram", 401)
        try:
            if request.content_length is not None and request.content_length > MAX_BODY:
                return _err("Слишком большой запрос", 413)
            raw = bytearray()
            async for chunk in request.content.iter_chunked(8192):
                raw.extend(chunk)
                if len(raw) > MAX_BODY:
                    return _err("Слишком большой запрос", 413)
            data = json.loads(raw, parse_constant=lambda _: _invalid_number())
            return _json_resp(run_tool(data))
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
            return _err("Не удалось разобрать запрос", 400)
        except ValueError as exc:
            return _err(str(exc), 400)

    app.router.add_post("/api/miniapp/instagram/tools", instagram_tools)


def _invalid_number():
    raise ValueError("Показатели должны быть конечными числами")
