"""«Торговый квартал» (изобретение №50) — маршруты мини-аппа.

РАЗРЫВ. Квартал соседей-продавцов жил ТОЛЬКО в команде бота `/quarter`:
вступление, выход и поиск соседа с товаром набирались текстом. Владелец,
который ведёт продажи в мини-аппе, не видел ни своего квартала, ни того,
сколько в нём витрин, и когда товара не было — терял покупателя молча.

Что здесь НЕ меняется по сравнению с ботом: правила квартала считает
`services/trade_quarter` — вступление по своему решению, себя соседом не
предлагаем, сосед годится только с наличием и ценой, проверенность —
подтверждённые заказы, а не звёзды. Передача покупателя — это ТЕКСТ со
ссылкой, который владелец отправляет сам: ни телефона, ни переписки соседу
отсюда не уходит, и ни одна из этих ручек ничего покупателю не шлёт.
"""
from __future__ import annotations

from aiohttp import web


def setup_routes(app: web.Application, pool) -> None:
    from services import owner_reason as _owner_reason
    from services import trade_quarter as _tq
    from services.mini_app_api import _err, _get_uid, _json_resp, log

    def _hint(quarter: str) -> str:
        if quarter:
            return ("Передача — это текст со ссылкой, который вы отправляете "
                    "покупателю сами. Ни телефона, ни переписки соседу не уходит. "
                    "Квартал ничего не берёт за передачу.")
        return ("Пока вы ни в каком квартале: ваша витрина в нём не участвует и "
                "соседей не видно. Название квартала — это район или ниша, "
                "например «Левый берег, шины».")

    async def quarter_get(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            quarter = await _tq.quarter_of(pool, uid)
            mates = await _tq.members(pool, quarter, without=uid) if quarter else []
        except Exception as exc:
            log.exception("quarter get owner=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать торговый квартал.")
        return _json_resp({
            "quarter": quarter,
            # Пустой квартал не выдаём за сеть: витрин соседей видно числом.
            "members": len(mates),
            "name_max": int(_tq.NAME_MAX),
            "hint": _hint(quarter),
        })

    async def quarter_join(request: web.Request) -> web.Response:
        """Вступить. Решение владельца: само по себе это не происходит."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        body = await _read(request)
        said = str((body or {}).get("quarter") or "")
        if not _tq.valid_name(said):
            return _err(
                "Название квартала не подходит: район или ниша буквами, "
                f"до {int(_tq.NAME_MAX)} знаков.", 400)
        try:
            name = await _tq.join(pool, uid, said)
            saved = await _tq.quarter_of(pool, uid)
        except Exception as exc:
            log.exception("quarter join owner=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось вступить в квартал.")
        if not name or saved != name:
            # Перечитали: если не сохранилось, «вступили» писать нельзя.
            log.error("quarter join not saved owner=%s", uid)
            return _err("Вступление не сохранилось. Попробуйте ещё раз.", 503)
        return _json_resp({"ok": True, "quarter": name})

    async def quarter_leave(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            before = await _tq.quarter_of(pool, uid)
            if not before:
                return _err("Вы и так ни в каком квартале.", 409)
            await _tq.leave(pool, uid)
            after = await _tq.quarter_of(pool, uid)
        except Exception as exc:
            log.exception("quarter leave owner=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось выйти из квартала.")
        if after:
            log.error("quarter leave not saved owner=%s", uid)
            return _err("Выход не сохранился. Попробуйте ещё раз.", 503)
        return _json_resp({"ok": True, "quarter": ""})

    async def quarter_search(request: web.Request) -> web.Response:
        """Сосед с товаром. Ничего не пишет и никому не отправляет."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        body = await _read(request)
        want = " ".join(str((body or {}).get("want") or "").split())[:200]
        if not want:
            return _err("Напишите, какого товара нет.", 400)
        try:
            quarter = await _tq.quarter_of(pool, uid)
            if not quarter:
                return _err("Сначала вступите в квартал.", 409)
            found = await _tq.neighbours_with(pool, uid, want)
        except Exception as exc:
            log.exception("quarter search owner=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось поискать соседей.")
        offers = found.get("offers") or []
        return _json_resp({
            "quarter": str(found.get("quarter") or ""),
            "members": int(found.get("members") or 0),
            "offers": [{
                "seller": o.get("seller") or "",
                "city": o.get("city") or "",
                "name": o.get("name") or "",
                "price_cents": int(o.get("price_cents") or 0),
                "currency": o.get("currency") or "",
                "link": o.get("link") or "",
                # Проверенность — факты, а не звёзды: так её пишет сам сервис.
                "trust": o.get("trust") or "",
                # Готовый текст для покупателя: отправляет его владелец сам.
                "hand_over": _tq.hand_over_text(o),
            } for o in offers],
        })

    async def _read(request: web.Request):
        try:
            return await request.json()
        except Exception:
            return {}

    app.router.add_get("/api/miniapp/sales/quarter", quarter_get)
    app.router.add_post("/api/miniapp/sales/quarter/join", quarter_join)
    app.router.add_post("/api/miniapp/sales/quarter/leave", quarter_leave)
    app.router.add_post("/api/miniapp/sales/quarter/search", quarter_search)
