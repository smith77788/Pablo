"""Маршрут блока «Что дальше» на карточках объектов (services/object_next)."""
from __future__ import annotations

from aiohttp import web

from services import object_next

_LIMITS = {"account": (1, 2147483647), "channel": (-(2**63), 2**63 - 1), "bot": (1, 2**63 - 1)}


def parse_ref(kind: str, raw: str) -> int | None:
    """Номер объекта из адреса или None, если вид или номер негодны."""
    bounds = _LIMITS.get(kind)
    text = str(raw or "")
    body = text[1:] if text.startswith("-") else text
    if bounds is None or not body.isascii() or not body.isdigit() or body.startswith("0"):
        return None
    value = int(text)
    lo, hi = bounds
    return value if lo <= value <= hi and value != 0 else None


def setup_routes(app: web.Application, pool) -> None:
    from services.mini_app_api import _err, _get_uid, _json_resp, log

    async def object_next_steps(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Войдите в приложение", 401)
        kind = request.match_info.get("kind", "")
        obj_id = parse_ref(kind, request.match_info.get("obj_id", ""))
        if obj_id is None:
            return _err("Неверный объект", 400)
        try:
            steps = await object_next.steps_for(pool, uid, kind, obj_id)
        except Exception:  # noqa: BLE001 — граница маршрута
            log.exception("object_next uid=%s kind=%s", uid, kind)
            return _err("Подсказки сейчас недоступны. Повторите позже.", 503)
        if steps is None:
            return _err("Объект не найден", 404)
        return _json_resp({"ok": True, "kind": kind, "steps": steps})

    app.router.add_get("/api/miniapp/object/{kind}/{obj_id}/next", object_next_steps)
