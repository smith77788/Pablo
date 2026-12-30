"""Подготовленное второе касание — маршруты мини-аппа.

Изобретение №20: к нужному часу лежит готовое второе и третье сообщение,
собранное из слов САМОГО клиента, и владелец отправляет его одним нажатием.
Карточки приходили только в бота. В мини-аппе — ГЛАВНОМ интерфейсе
(docs/INTENT.md, замысел 3) — их не было: деньги, которые уже назвали себя,
владелец видел лишь там, где он не работает (замыслы 7, 8, 9).

Границы подсистемы держатся дословно:
* само ничего не уходит — сообщение уходит только по нажатию владельца;
* пишем только тому, кто написал первым, и чей разговор не закрыт заказом;
* касаний ровно два, третьего не будет;
* «не нужно» закрывает диалог для касаний навсегда.

* `GET  /api/miniapp/touches` — что готово к отправке прямо сейчас.
* `POST /api/miniapp/touch/{did}/send` — отправить готовое касание.
* `POST /api/miniapp/touch/{did}/off` — больше не предлагать по этому диалогу.
"""
from __future__ import annotations

import asyncio

import aiohttp
from aiohttp import web

LIST_CAP = 20


def setup_routes(app: web.Application, pool) -> None:
    """Зарегистрировать маршруты второго касания."""
    from services import owner_reason as _owner_reason
    from services.mini_app_api import _err, _get_uid, _json_resp, _list_limit, log

    async def touches(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        limit = _list_limit(request, LIST_CAP, 50)
        from services import second_touch as _st
        try:
            rows = await _st.due_for(pool, uid, limit)
            ready = [await _st.prepare(pool, r) for r in rows]
        except Exception as exc:
            log.exception("touches uid=%d", uid)
            return _owner_reason.response(exc)
        return _json_resp({
            "touches": [{
                "dialog_id": t["dialog_id"],
                "bot_id": t["bot_id"],
                "chat_id": t["chat_id"],
                "touch": t["touch"],
                "hours": round(float(t["hours"] or 0), 1),
                "body": t["body"],
            } for t in ready],
            "max_touches": _st.MAX_TOUCHES,
        })

    def _did(request: web.Request) -> int | None:
        try:
            return int(request.match_info["did"])
        except (KeyError, TypeError, ValueError):
            return None

    async def send(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        did = _did(request)
        if did is None:
            return _err("Не указан разговор", 400)
        try:
            body_in = await request.json()
        except Exception:
            body_in = {}
        if not isinstance(body_in, dict):
            return _err("Ожидается объект с номером касания", 400)
        try:
            n = int(body_in.get("touch"))
        except (TypeError, ValueError):
            return _err("Не указан номер касания", 400)
        from services import second_touch as _st
        if n < 1 or n > _st.MAX_TOUCHES:
            return _err(f"Касаний всего {_st.MAX_TOUCHES}", 400)
        try:
            dialog = await _st.dialog_of(pool, did, uid)
            if not dialog:
                return _err("Разговор не найден", 404)
            if n in _st.touches_done(dialog):
                return _err("Это касание уже отправлено", 409)
            if _st.touches_off(dialog):
                return _err("По этому разговору касания выключены", 409)
            # Текст собирается ЗАНОВО на сервере: то, что уйдёт клиенту, не
            # приходит из браузера. Иначе в сообщение попала бы любая строка,
            # а подсистема обещает слова клиента и цену строго из прайса.
            persona = await _st.persona_of(pool, dialog.get("persona_id"))
            question = _st.client_question(dialog.get("history"))
            product = _st.product_of(
                await _st.products_of(pool, dialog.get("persona_id")), question)
            text = _st.draft(n, question=question, product=product, persona=persona)
            async with asyncio.timeout(25), aiohttp.ClientSession() as http:
                ok = await _st.send_touch(pool, http, dialog=dialog, n=n, body=text)
        except asyncio.TimeoutError:
            return _json_resp({"sent": False,
                               "reason": "Telegram не ответил вовремя. "
                                         "Проверьте в разговоре, ушло ли сообщение."})
        except Exception as exc:
            log.exception("touch send uid=%d dialog=%d", uid, did)
            return _owner_reason.response(exc)
        if not ok:
            return _json_resp({"sent": False,
                               "reason": "Telegram не принял сообщение. "
                                         "Проверьте, работает ли точка продаж."})
        return _json_resp({"sent": True, "body": text, "reason": ""})

    async def off(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        did = _did(request)
        if did is None:
            return _err("Не указан разговор", 400)
        from services import second_touch as _st
        try:
            dialog = await _st.dialog_of(pool, did, uid)
            if not dialog:
                return _err("Разговор не найден", 404)
            await _st.turn_off(pool, did)
        except Exception as exc:
            log.exception("touch off uid=%d dialog=%d", uid, did)
            return _owner_reason.response(exc)
        return _json_resp({"off": True})

    app.router.add_get("/api/miniapp/touches", touches)
    app.router.add_post("/api/miniapp/touch/{did}/send", send)
    app.router.add_post("/api/miniapp/touch/{did}/off", off)
