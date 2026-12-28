"""История целей навигатора — в мини-аппе (S3, модуль intent_engine).

В боте у «Навигатора целей» были «📜 История целей», карточка цели и смена
стратегии (безопасная, сбалансированная, быстрая, масштабируемая) с новым
прогнозом. Мини-апп собирал план по описанию (`/api/miniapp/intent/plan`), но
цели, поставленные в боте, и их статусы не видел, а стратегию сменить было
нельзя.

Здесь три ручки:

* ``GET /api/miniapp/intents`` — цели владельца, новые сверху, со статусом и
  прогнозом по выбранной стратегии;
* ``GET /api/miniapp/intents/{intent_id}`` — карточка: этапы, риски и прогноз;
* ``POST /api/miniapp/intents/{intent_id}/strategy`` — сменить стратегию, как
  кнопками в боте: прогноз пересчитывает тот же ``forecast_execution``.

Новое по сравнению с ботом — сравнение стратегий: карточка показывает прогноз
сразу по всем четырём (время, риск, вероятность успеха), а не по одной за раз.
Владелец выбирает по цифрам, а не перебирая кнопки. Сменить стратегию можно
только у цели, которая ещё не запущена: у идущей или завершённой новая
стратегия ничего бы не изменила, а прогноз в карточке стал бы неправдой.
"""
from __future__ import annotations

import json

from aiohttp import web

from services import owner_reason as _owner_reason

STRATEGIES = ("safest", "balanced", "fastest", "scalable")
# Стратегию меняют до запуска; у идущей и завершённой цели прогноз уже не нужен.
EDITABLE = ("draft", "ready")
STATUS_RU = {
    "draft": "черновик", "ready": "готова к запуску", "executing": "выполняется",
    "completed": "завершена", "failed": "завершилась с ошибкой",
    "cancelled": "отменена",
}
TYPE_RU = {
    "presence": "Присутствие в гео", "network": "Построить сеть",
    "audit": "Проверить и починить", "sync": "Синхронизация",
    "strike": "Жалобы и удар", "visibility": "Видимость в поиске",
    "growth": "Рост подписчиков", "broadcast": "Рассылка", "custom": "Своя задача",
}
MIN_PLAN = "starter"
LIST_MAX = 100


def as_dict(raw) -> dict:
    """JSONB из базы: словарь, строка с JSON или пусто. Битое — пустой словарь."""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw:
        try:
            val = json.loads(raw)
        except ValueError:
            return {}
        return val if isinstance(val, dict) else {}
    return {}


def forecast_view(fc: dict) -> dict | None:
    """Прогноз для экрана: минуты и проценты. Пустой прогноз — None, не нули."""
    if not fc or "duration_minutes" not in fc:
        return None

    def pct(key):
        try:
            return int(round(float(fc.get(key) or 0) * 100))
        except (TypeError, ValueError):
            return 0
    return {
        "minutes": int(fc.get("duration_minutes") or 0),
        "risk": pct("risk_score"),
        "load": pct("load_score"),
        "success": pct("success_probability"),
    }


def compare_strategies(plan: dict) -> list[dict]:
    """Прогноз по всем четырём стратегиям — то, что бот показывал по одной."""
    from services.intent_planner import STRATEGY_LABELS, forecast_execution
    return [{"strategy": s, "label": STRATEGY_LABELS.get(s, s),
             **(forecast_view(forecast_execution(plan, strategy=s)) or {})}
            for s in STRATEGIES]


def intent_row(r) -> dict:
    from services.intent_planner import STRATEGY_LABELS
    status = str(r["status"] or "")
    strategy = str(r["strategy"] or "balanced")
    return {
        "id": int(r["id"]),
        "type": r["intent_type"],
        "type_label": TYPE_RU.get(r["intent_type"], TYPE_RU["custom"]),
        "description": r["description"] or "",
        "status": status,
        "status_label": STATUS_RU.get(status, "неизвестно"),
        "strategy": strategy,
        "strategy_label": STRATEGY_LABELS.get(strategy, strategy),
        "editable": status in EDITABLE,
        "forecast": forecast_view(as_dict(r["forecast"])),
        "created_at": r["created_at"].isoformat() if r["created_at"] else None,
    }


def setup_routes(app: web.Application, pool) -> None:
    from services.mini_app_api import _err, _get_uid, _json_resp, log

    async def _plan_ok(uid: int) -> bool:
        from bot.utils.subscription import require_plan
        return await require_plan(pool, uid, MIN_PLAN)

    def _intent_id(request: web.Request) -> int | None:
        try:
            v = int(request.match_info["intent_id"])
        except (KeyError, ValueError):
            return None
        return v if v > 0 else None

    async def _card(uid: int, intent_id: int) -> dict | None:
        from database import db as _db
        row = await _db.get_intent(pool, intent_id, uid)
        if not row:
            return None
        plan = as_dict(row["plan"])
        return {**intent_row(row),
                "goal": str(plan.get("goal") or ""),
                "steps": [str(s) for s in plan.get("steps") or [] if s],
                "risks": [str(s) for s in plan.get("risks") or [] if s][:5],
                "strategies": compare_strategies(plan)}

    async def intents_list(request: web.Request) -> web.Response:
        """Цели навигатора: поставленные в боте и в мини-аппе, новые сверху."""
        from services.mini_app_api import _list_limit, _list_offset, _page_meta
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        limit = _list_limit(request, 20, LIST_MAX)
        offset = _list_offset(request)
        try:
            if not await _plan_ok(uid):
                return _json_resp({"locked": True, "min_plan": MIN_PLAN, "items": [],
                                   "total": 0, **_page_meta(offset, limit, 0, 0)})
            # Страницей и с честным итогом: десять последних целей не должны
            # выглядеть как все цели владельца.
            rows = await pool.fetch(
                "SELECT * FROM intents WHERE owner_id=$1 "
                "ORDER BY created_at DESC, id DESC LIMIT $2 OFFSET $3",
                uid, limit, offset)
            total = int(await pool.fetchval(
                "SELECT COUNT(*) FROM intents WHERE owner_id=$1", uid) or 0)
        except Exception as exc:  # noqa: BLE001 — граница маршрута
            log.exception("intents_list uid=%d", uid)
            return _owner_reason.response(exc, fallback="Не удалось загрузить цели")
        items = [intent_row(r) for r in rows]
        return _json_resp({"items": items, "total": total,
                           **_page_meta(offset, limit, len(items), total)})

    async def intent_detail(request: web.Request) -> web.Response:
        """Карточка цели с прогнозом по всем стратегиям."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        intent_id = _intent_id(request)
        if intent_id is None:
            return _err("Неверный номер цели", 400)
        try:
            if not await _plan_ok(uid):
                return _err("Цели навигатора доступны с тарифа Starter", 403)
            card = await _card(uid, intent_id)
        except Exception as exc:  # noqa: BLE001 — граница маршрута
            log.exception("intent_detail uid=%d id=%d", uid, intent_id)
            return _owner_reason.response(exc, fallback="Не удалось открыть цель")
        if card is None:
            return _err("Цель не найдена", 404)
        return _json_resp(card)

    async def intent_strategy(request: web.Request) -> web.Response:
        """Сменить стратегию незапущенной цели — как кнопками в боте."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        intent_id = _intent_id(request)
        if intent_id is None:
            return _err("Неверный номер цели", 400)
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001 — пустое или битое тело
            body = {}
        strategy = body.get("strategy") if isinstance(body, dict) else None
        if strategy not in STRATEGIES:
            return _err("Стратегия — безопасная, сбалансированная, быстрая или масштабируемая", 400)
        try:
            if not await _plan_ok(uid):
                return _err("Цели навигатора доступны с тарифа Starter", 403)
            from database import db as _db
            from services.intent_planner import forecast_execution
            row = await _db.get_intent(pool, intent_id, uid)
            if not row:
                return _err("Цель не найдена", 404)
            if row["status"] not in EDITABLE:
                return _err("Стратегию меняют до запуска: эта цель уже "
                            + STATUS_RU.get(row["status"], "не черновик"), 409)
            forecast = forecast_execution(as_dict(row["plan"]), strategy=strategy)
            await _db.update_intent_strategy(pool, intent_id, uid, strategy, forecast)
            card = await _card(uid, intent_id)
        except Exception as exc:  # noqa: BLE001 — граница маршрута
            log.exception("intent_strategy uid=%d id=%d", uid, intent_id)
            return _owner_reason.response(exc, fallback="Не удалось сменить стратегию")
        if card is None:
            return _err("Цель не найдена", 404)
        return _json_resp(card)

    app.router.add_get("/api/miniapp/intents", intents_list)
    app.router.add_get("/api/miniapp/intents/{intent_id}", intent_detail)
    app.router.add_post("/api/miniapp/intents/{intent_id}/strategy", intent_strategy)
