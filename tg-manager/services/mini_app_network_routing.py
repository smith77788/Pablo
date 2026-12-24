"""Веса маршрутов роя — в мини-аппе (S3, модуль «сеть»).

В боте «⚖️ Веса роутинга» (тариф enterprise) показывали, с какой вероятностью
пользователь, уходящий из бота-входа, попадёт в каждый бот роя, и давали
поменять вес или сбросить все. Выбор цели читает именно bot_routing_weights
(db.get_weighted_routing_target), а мини-апп этих весов не знал вовсе: экран
роя показывал managed_bots.swarm_weight — другое поле, которое маршрут не
читает. Владелец мог «настроить» рой в мини-аппе и не изменить ничего.

Здесь — список весов, смена веса одного бота (0–10, как в боте) и сброс.
Чужой бот сюда не попадает: вес пишем только после проверки, что бот —
владельца и не удалён.
"""
from __future__ import annotations

import math

from aiohttp import web

MIN_PLAN = "enterprise"
MAX_WEIGHT = 10.0


def parse_weight(raw) -> float | None:
    """Вес из тела запроса: число 0–10, запятая как точка. Иначе None."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, str):
        raw = raw.strip().replace(",", ".")
    try:
        w = float(raw)
    except (TypeError, ValueError):
        return None
    if math.isnan(w) or w < 0 or w > MAX_WEIGHT:
        return None
    return round(w, 2)


def weight_rows(rows) -> list[dict]:
    """Строки весов с долей трафика каждого бота в его кластере."""
    items = [{
        "bot_id": int(r["bot_id"]),
        "username": r["username"] or "",
        "name": r["first_name"] or "",
        "cluster": r["cluster"] or "default",
        "role": r["bot_role"] or "general",
        "weight": float(r["weight"] if r["weight"] is not None else 1.0),
        "score": float(r["score"] or 0),
    } for r in rows]
    totals: dict[str, float] = {}
    for it in items:
        totals[it["cluster"]] = totals.get(it["cluster"], 0.0) + it["weight"]
    for it in items:
        t = totals[it["cluster"]]
        it["share"] = round(it["weight"] * 100 / t) if t > 0 else 0
    return items


def setup_routes(app: web.Application, pool) -> None:
    from services import owner_reason as _owner_reason
    from services.mini_app_api import _err, _get_uid, _json_resp, log

    async def _plan_ok(uid: int) -> bool:
        from bot.utils.subscription import require_plan
        return await require_plan(pool, uid, MIN_PLAN)

    async def _list(uid: int) -> list[dict]:
        from database import db as _db
        return weight_rows(await _db.get_routing_weights_for_user(pool, uid))

    async def routing_list(request: web.Request) -> web.Response:
        """Боты роя владельца с весом маршрута и долей трафика в кластере."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            if not await _plan_ok(uid):
                return _json_resp({"locked": True, "min_plan": MIN_PLAN, "items": []})
            items = await _list(uid)
        except Exception as exc:  # noqa: BLE001 — граница маршрута
            log.exception("network_routing_list uid=%d", uid)
            return _owner_reason.response(exc, fallback="Не удалось загрузить веса маршрутов")
        return _json_resp({"locked": False, "items": items})

    async def routing_set(request: web.Request) -> web.Response:
        """Вес маршрута одного бота: 0 — не получает трафик, 1 — обычный."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            bot_id = 0
        if not 0 < bot_id <= 2**52:
            return _err("Неверный номер бота", 400)
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001 — неразборчивое тело
            body = None
        weight = parse_weight(body.get("weight") if isinstance(body, dict) else None)
        if weight is None:
            return _err("Вес — число от 0 до 10, например 1,5", 400)
        try:
            if not await _plan_ok(uid):
                return _err("Веса маршрутов доступны на тарифе Enterprise", 403)
            owned = await pool.fetchval(
                "SELECT 1 FROM managed_bots WHERE bot_id=$1 AND added_by=$2 "
                "AND deleted_at IS NULL", bot_id, uid)
            if not owned:
                return _err("Бот не найден", 404)
            from database import db as _db
            await _db.set_routing_weight(pool, bot_id, weight)
            items = await _list(uid)
        except Exception as exc:  # noqa: BLE001 — граница маршрута
            log.exception("network_routing_set uid=%d bot=%d", uid, bot_id)
            return _owner_reason.response(exc, fallback="Не удалось сохранить вес")
        log.info("network_routing_set uid=%d bot=%d weight=%.2f via=app", uid, bot_id, weight)
        return _json_resp({"ok": True, "bot_id": bot_id, "weight": weight, "items": items})

    async def routing_reset(request: web.Request) -> web.Response:
        """Сбросить все веса владельца: трафик снова делится поровну."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            if not await _plan_ok(uid):
                return _err("Веса маршрутов доступны на тарифе Enterprise", 403)
            from database import db as _db
            await _db.reset_routing_weights(pool, uid)
            items = await _list(uid)
        except Exception as exc:  # noqa: BLE001 — граница маршрута
            log.exception("network_routing_reset uid=%d", uid)
            return _owner_reason.response(exc, fallback="Не удалось сбросить веса")
        log.info("network_routing_reset uid=%d via=app", uid)
        return _json_resp({"ok": True, "items": items})

    app.router.add_get("/api/miniapp/network/routing", routing_list)
    app.router.add_post("/api/miniapp/network/routing/reset", routing_reset)
    app.router.add_post("/api/miniapp/network/routing/{bot_id}", routing_set)
