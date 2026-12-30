"""Итог дня продавца — маршруты мини-аппа.

Вечерний итог (заказы и деньги за сутки, кто ждёт подтверждения, что
спрашивали, а в прайсе нет, сколько переписок без ответа) жил только в боте:
одно сообщение в 20–23 по Москве и кнопка «🔕 Не присылать итог». В
мини-аппе — ГЛАВНОМ интерфейсе (docs/INTENT.md, замысел 3) — его не было
совсем: ни посмотреть сегодняшние цифры, когда они нужны, ни вернуть
выключенную сводку.

Выключатель был ОДНОСТОРОННИМ: `sales_evening.mute` ставил muted=TRUE, а
снять этот флаг было нечем ни в боте, ни в мини-аппе. Нажав «не присылать»
один раз, владелец терял дневную сводку навсегда — это замысел 8.

* `GET  /api/miniapp/evening` — цифры за сутки и состояние рассылки.
* `POST /api/miniapp/evening/mute` — выключить итог или вернуть его.
"""
from __future__ import annotations

from aiohttp import web


def setup_routes(app: web.Application, pool) -> None:
    """Зарегистрировать маршруты итога дня."""
    from services import owner_reason as _owner_reason
    from services.mini_app_api import _err, _get_uid, _json_resp, log

    async def evening(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import sales_evening as _se
        try:
            day = await _se.read(pool, uid)
            st = await _se.state(pool, uid)
        except Exception as exc:
            log.exception("evening uid=%d", uid)
            return _owner_reason.response(exc)
        # Суммы — ПО ВАЛЮТАМ, как и в сообщении бота: складывать разные
        # валюты в одно число нельзя.
        sums = [{"cents": int(c), "currency": cur, "orders": int(n)}
                for c, cur, n in (day.get("sums") or ())]
        return _json_resp({
            "sums": sums,
            "orders": sum(s["orders"] for s in sums),
            "waiting": int(day.get("waiting") or 0),
            "talks": int(day.get("talks") or 0),
            "forgotten": int(day.get("forgotten") or 0),
            "missing": [{"phrase": str(m.get("phrase") or "")[:60],
                         "people": int(m.get("people") or 0)}
                        for m in (day.get("missing") or ())],
            "muted": bool(st.get("muted")),
            "sent_on": st.get("sent_on"),
            # Пустой день бот не присылает — экран должен говорить это прямо,
            # иначе «ничего не пришло» читается как поломка.
            "empty": not (sums or day.get("waiting") or day.get("talks")
                          or day.get("missing")),
        })

    async def evening_mute(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        muted = bool(body.get("muted", True))
        from services import sales_evening as _se
        try:
            if muted:
                await _se.mute(pool, uid)
            else:
                await _se.unmute(pool, uid)
            st = await _se.state(pool, uid)
        except Exception as exc:
            log.exception("evening_mute uid=%d", uid)
            return _owner_reason.response(exc)
        if bool(st.get("muted")) is not muted:
            return _err("База не подтвердила новое состояние итога дня", 503)
        return _json_resp({
            "ok": True, "muted": muted,
            "message": "Итог дня больше не придёт. Вернуть его можно здесь же."
                       if muted else
                       "Итог дня снова будет приходить вечером, если за день "
                       "было что считать.",
        })

    app.router.add_get("/api/miniapp/evening", evening)
    app.router.add_post("/api/miniapp/evening/mute", evening_mute)
