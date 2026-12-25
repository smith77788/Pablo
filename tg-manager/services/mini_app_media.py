"""Маршруты загрузки медиа с устройства (см. services/media_uploads.py)."""
from __future__ import annotations

import re
from math import ceil
from time import monotonic

from aiohttp import web


def setup_routes(app: web.Application, pool) -> None:
    from services import owner_reason as _owner_reason
    from services.mini_app_api import (
        _err, _get_uid, _json_resp, bad_body_response, log,
        read_upload,
    )
    from services.mini_app_integrations import _public_base
    from services import media_uploads as mu

    def upload_link(request, res):
        response = _json_resp({"ok": True, "url": mu.public_url(_public_base(request), res["token"]),
                               "mime": res["mime"], "size": res["size"]})
        response.headers["Cache-Control"] = "private, no-store"
        return response

    async def media_upload(request: web.Request) -> web.Response:
        """POST /api/miniapp/media/upload (multipart, поле file) → {url}."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        if not (request.headers.get("Content-Type") or "").lower().startswith("multipart/"):
            return _err("Файл не приложен", 400)
        try:
            blob = b""
            reader = await request.multipart()
            async for part in reader:
                if part.name == "file":
                    try:
                        blob = await read_upload(part, mu.MAX_BYTES)
                    except ValueError:
                        return _err(f"Файл больше {mu.MAX_BYTES // (1024 * 1024)} МБ", 413)
                    break
            res = await mu.store(pool, uid, blob)
        except mu.UploadRejected as e:
            return _err(str(e), 400)
        except Exception as exc:
            bad = bad_body_response(request, exc)
            if bad is not None:
                return bad
            log.exception("media_upload uid=%s", uid)
            return _owner_reason.response(exc, fallback="Файл не загружен.")
        return upload_link(request, res)

    async def media_receipt(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
            digest = body.get("sha256") if isinstance(body, dict) else None
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                return _err("Некорректный отпечаток файла", 400)
            res = await mu.find_recent(pool, uid, bytes.fromhex(digest))
        except Exception as exc:
            bad = bad_body_response(request, exc)
            if bad is not None:
                return bad
            log.exception("media_receipt uid=%s", uid)
            return _err("Не удалось проверить загрузку", 503)
        if res is None:
            return _err("Недавняя загрузка не найдена", 404)
        return upload_link(request, res)

    async def media_get(request: web.Request) -> web.Response:
        """GET /media/u/{token}: без входа, ссылку знает только владелец."""
        start = monotonic()
        got = await mu.load_public(pool, request.match_info.get("token", ""))
        if not got:
            return web.Response(status=404, text="not found")
        mime, data, ttl_seconds = got
        # Cache time starts at the HTTP response, not when PostgreSQL read the row.
        max_age = max(0, min(86400, ttl_seconds - ceil(monotonic() - start)))
        return web.Response(body=data, headers={
            "Content-Type": mime,
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "Content-Disposition": "inline",
            "Cache-Control": f"public, max-age={max_age}, must-revalidate",
            "Referrer-Policy": "no-referrer",
        })

    app.router.add_post("/api/miniapp/media/upload", media_upload)
    app.router.add_post("/api/miniapp/media/receipt", media_receipt)
    app.router.add_get("/media/u/{token}", media_get)
