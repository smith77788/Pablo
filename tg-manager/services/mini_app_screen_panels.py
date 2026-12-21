"""«Мои кнопки» на экранах — маршруты мини-аппа (services/screen_panels.py).

Один GET на сеанс отдаёт все панели владельца и каталог кнопок; PUT сохраняет
набор одного экрана. Скоуп — владелец запроса.
"""
from __future__ import annotations

import json

from aiohttp import web


def setup_routes(app: web.Application, pool) -> None:
    from services import screen_panels as sp
    from services.mini_app_api import _err, _get_uid, _json_resp

    async def _flows(uid: int) -> list:
        return await pool.fetch(
            "SELECT id, name FROM flow_definitions WHERE owner_id=$1 ORDER BY id DESC", uid)

    async def panels(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        rows = await pool.fetch(
            "SELECT screen, buttons FROM ui_screen_panels WHERE owner_id=$1", uid)
        out = {}
        for r in rows:
            b = r["buttons"]
            if isinstance(b, str):
                try:
                    b = json.loads(b)
                except ValueError:
                    b = []
            out[r["screen"]] = b if isinstance(b, list) else []
        flows = await _flows(uid)
        return _json_resp({
            "panels": out,
            "catalog": {
                "tiles": sp.tiles(),
                "actions": [{"key": k, "label": v} for k, v in sp.QUICK_ACTIONS.items()],
                "flows": [{"key": f["id"], "label": f["name"] or f"Цепочка №{f['id']}"}
                          for f in flows],
                "max": sp.MAX_BUTTONS,
            },
        })

    async def panel_save(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        screen = request.match_info.get("screen", "")
        if not sp.valid_screen(screen):
            return _err("Неверный экран", 400)
        try:
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        if not isinstance(body, dict):
            return _err("Неверный запрос", 400)
        flow_ids = {int(f["id"]) for f in await _flows(uid)}
        try:
            buttons = sp.clean_buttons(body.get("buttons"), flow_ids)
        except ValueError as e:
            return _err(str(e), 400)
        if buttons:
            await pool.execute(
                """INSERT INTO ui_screen_panels (owner_id, screen, buttons, updated_at)
                   VALUES ($1, $2, $3::jsonb, now())
                   ON CONFLICT (owner_id, screen)
                   DO UPDATE SET buttons=EXCLUDED.buttons, updated_at=now()""",
                uid, screen, json.dumps(buttons, ensure_ascii=False))
        else:
            await pool.execute(
                "DELETE FROM ui_screen_panels WHERE owner_id=$1 AND screen=$2", uid, screen)
        return _json_resp({"ok": True, "buttons": buttons})

    app.router.add_get("/api/miniapp/screen_panels", panels)
    app.router.add_put("/api/miniapp/screen_panels/{screen}", panel_save)
