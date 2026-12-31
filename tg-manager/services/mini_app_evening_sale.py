"""Вечерняя распродажа остатков (изобретение №13) — маршруты мини-аппа.

РАЗРЫВ. Включить распродажу можно было ТОЛЬКО в боте, одной кнопкой в меню
продавца: час начала там не спрашивают вовсе (всегда 19:00 по UTC), а ушло ли
хоть одно предложение, владелец не узнавал нигде — журнал
`evening_sale_offers` не читал никто.

Границы те же, что в боте, и сужены намеренно:
  * цену назначает владелец. Потолок скидки живёт в настройках магазина
    (`bot_sales_personas.discount_max_percent`); пока он нулевой, распродажи
    нет вовсе, и экран говорит это прямо, а не делает вид, что всё включено;
  * пишем только тем, кто сам искал такое и оставил поручение: один человек —
    одно предложение по товару в сутки. Это не рассылка, и отсюда её не
    сделать: список получателей здесь не задаётся;
  * час хранится по UTC — так его читает фоновый обход. Экрану отдаётся и час
    в зоне владельца, чтобы «19:00» не значило для него ночь.
"""
from __future__ import annotations

from aiohttp import web


def setup_routes(app: web.Application, pool) -> None:
    from services import evening_sale as _es
    from services import owner_reason as _owner_reason
    from services import owner_time as _ot
    from services.mini_app_api import _err, _get_uid, _json_resp, log

    async def _persona(uid, request: web.Request):
        """Персона владельца или None. Чужая персона не отличается от «нет»."""
        try:
            persona_id = int(request.match_info["persona_id"])
        except (KeyError, ValueError):
            return None, None
        # Владелец — в САМОМ запросе, а не проверкой после чтения.
        row = await pool.fetchrow(
            "SELECT id, owner_id, discount_max_percent, is_active"
            "  FROM bot_sales_personas WHERE id=$1 AND owner_id=$2",
            persona_id, uid)
        if not row or int(row["owner_id"]) != int(uid):
            return None, None
        return persona_id, row

    async def _local_hour(uid: int, hour: int) -> int:
        """Час UTC в зоне владельца. Зона неизвестна — тот же час."""
        try:
            zone = await _ot.owner_zone(pool, uid)
            from datetime import datetime, timezone
            now = datetime.now(timezone.utc).replace(
                hour=int(hour) % 24, minute=0, second=0, microsecond=0)
            return int(now.astimezone(zone).hour)
        except Exception:
            log.debug("evening: зона владельца неизвестна")
            return int(hour) % 24

    async def _state(uid: int, persona_id: int, persona) -> dict:
        rule = await _es.rule_of(pool, persona_id) or {}
        hour = int(rule.get("from_hour") or 19)
        cap = int(persona["discount_max_percent"] or 0)
        left = await _es.leftovers(pool, persona_id)
        note = ""
        if cap <= 0:
            note = ("Потолок скидки в настройках магазина — 0%. Пока он"
                    " нулевой, никому ничего не уйдёт: цену за вас мы не"
                    " придумываем.")
        elif not left:
            note = ("Сегодня в наличии нет ни одной позиции — предлагать"
                    " нечего. Включённая распродажа сама по себе ничего не"
                    " отправит.")
        return {
            "enabled": bool(rule.get("enabled")),
            "from_hour": hour,
            "from_hour_local": await _local_hour(uid, hour),
            "zone": _ot.zone_name(await _ot.owner_zone(pool, uid)),
            "cap_percent": cap,
            "min_percent": _es.MIN_PERCENT,
            "last_hour": _es.LAST_HOUR,
            "leftovers": len(left),
            "stats": await _es.stats(pool, persona_id, uid),
            "note": note,
            "rule": ("Предложение уходит только тем, кто сам искал такое и"
                     " оставил поручение: один человек — одно предложение по"
                     " товару в сутки. Это не рассылка."),
        }

    async def evening(request: web.Request) -> web.Response:
        """Состояние распродажи: включена ли, с какого часа, что уже ушло."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        persona_id, persona = await _persona(uid, request)
        if not persona_id:
            return _err("Магазин не найден", 404)
        try:
            return _json_resp(await _state(uid, persona_id, persona))
        except Exception as exc:
            log.exception("evening state owner=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать настройки распродажи.")

    async def evening_set(request: web.Request) -> web.Response:
        """Включить или выключить распродажу и назначить час начала."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        persona_id, persona = await _persona(uid, request)
        if not persona_id:
            return _err("Магазин не найден", 404)
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        enabled = bool(body.get("enabled"))
        raw = body.get("from_hour", 19)
        try:
            hour = int(raw)
        except (TypeError, ValueError):
            return _err("Час начала — число от 0 до 23")
        if not 0 <= hour <= _es.LAST_HOUR:
            return _err(f"Час начала — от 0 до {_es.LAST_HOUR}")
        try:
            await _es.set_rule(pool, persona_id, uid,
                               enabled=enabled, from_hour=hour)
            # Перечитываем: «сохранил» без перечитывания — это обещание, а не
            # факт (tests/test_no_blind_writes.py).
            saved = await _es.rule_of(pool, persona_id) or {}
            if bool(saved.get("enabled")) != enabled \
                    or int(saved.get("from_hour") or -1) != hour:
                return _err("Настройка не сохранилась — попробуйте ещё раз", 503)
            state = await _state(uid, persona_id, persona)
        except Exception as exc:
            log.exception("evening set owner=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось сохранить настройки распродажи.")
        return _json_resp({"ok": True, **state})

    app.router.add_get("/api/miniapp/sales/evening/{persona_id}", evening)
    app.router.add_post("/api/miniapp/sales/evening/{persona_id}", evening_set)
