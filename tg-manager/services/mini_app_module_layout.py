"""Personal page layouts: presentation only, never grants or dispatches actions."""
from __future__ import annotations

import json

import asyncpg
from aiohttp import web

PATH = "/api/miniapp/module-layout/{module}"
DEFAULTS = {
    "dashboard_analytics": ("overview", "pulse", "trends", "top", "seo", "geo", "activity"),
    "audience_segments": ("aud_overview", "aud_segments", "aud_insights"),
    "bot_detail_kpis": (
        "bot_active_subscribers", "bot_total_subscribers", "bot_active_funnels", "bot_auto_replies",
    ),
}
OPTIONAL = {"dashboard_analytics": ("coverage",), "audience_segments": ("aud_guide",)}
MAX_BODY = 1024
MAX_REVISION = (1 << 53) - 1


def _response(data, status=200):
    return web.json_response(data, status=status, headers={"Cache-Control": "private, no-store"})


def _error(message, status):
    return _response({"error": message}, status)


def _valid_blocks(module, blocks):
    allowed = DEFAULTS[module] + OPTIONAL.get(module, ())
    return (
        isinstance(blocks, list) and len(blocks) <= len(allowed)
        and all(type(block) is str and block in allowed for block in blocks)
        and len(set(blocks)) == len(blocks)
    )


_BODY_KEY = web.RequestKey("miniapp_module_layout_body", bytes)


async def read_bounded_body(request):
    """Read the stream once, even when a middleware validates JSON first."""
    if _BODY_KEY in request:
        return request[_BODY_KEY]
    raw = bytearray()
    async for chunk in request.content.iter_chunked(MAX_BODY + 1):
        raw.extend(chunk)
        if len(raw) > MAX_BODY:
            raise OverflowError
    body = bytes(raw)
    request[_BODY_KEY] = body
    return body


def setup_routes(app: web.Application, pool, get_uid) -> None:
    async def layout(request):
        # Not a URL-ticket/download endpoint. The owner comes from the
        # existing signed WebView authorization, never from URL/body IDs.
        uid = get_uid(request) if request.headers.get("Authorization", "").startswith("Bearer ") else None
        if not uid:
            return _error("Требуется вход", 401)
        module = request.match_info["module"]
        if module not in DEFAULTS:
            return _error("У этого модуля нет редактора страницы", 404)
        try:
            if request.method in {"GET", "HEAD"}:
                row = await pool.fetchrow(
                    "SELECT revision, blocks FROM miniapp_module_layouts "
                    "WHERE owner_id=$1 AND module_key=$2",
                    uid, module, timeout=3,
                )
                blocks = row["blocks"] if row else None
                # A newer module can retire a block. Never activate an unknown ID.
                return _response({
                    "revision": row["revision"] if row else 0,
                    "blocks": blocks if _valid_blocks(module, blocks) else list(DEFAULTS[module]),
                })

            try:
                body = json.loads(await read_bounded_body(request))
            except OverflowError:
                return _error("Раскладка слишком большая", 413)
            except (ValueError, UnicodeError, RecursionError):
                return _error("Некорректная раскладка", 400)
            if (
                type(body) is not dict or set(body) != {"revision", "blocks"}
                or type(body["revision"]) is not int or not 0 <= body["revision"] < MAX_REVISION
                or (body["blocks"] is not None and not _valid_blocks(module, body["blocks"]))
            ):
                return _error("Некорректная раскладка", 400)
            revision, blocks = body["revision"], body["blocks"]
            if revision == 0:
                written = await pool.fetchval(
                    "INSERT INTO miniapp_module_layouts(owner_id,module_key,revision,blocks) "
                    "VALUES($1,$2,1,$3::text[]) ON CONFLICT(owner_id,module_key) DO NOTHING "
                    "RETURNING revision",
                    uid, module, blocks, timeout=3,
                )
            else:
                written = await pool.fetchval(
                    "UPDATE miniapp_module_layouts SET revision=revision+1,blocks=$4::text[] "
                    "WHERE owner_id=$1 AND module_key=$2 AND revision=$3 RETURNING revision",
                    uid, module, revision, blocks, timeout=3,
                )
            if written is None:
                return _error("Раскладка уже изменилась. Откройте редактор заново.", 409)
            return _response({"revision": written, "blocks": list(DEFAULTS[module]) if blocks is None else blocks})
        except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError):
            return _error("Не удалось подтвердить раскладку. Откройте редактор заново.", 503)

    app.router.add_get(PATH, layout)
    app.router.add_put(PATH, layout)
