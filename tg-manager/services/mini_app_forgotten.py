"""«Забытые деньги» — маршруты мини-аппа.

Кто спрашивал о покупке и не получил ответа, жило только в боте
(`bot/handlers/sales_forgotten.py`, команда `/forgotten` и карточки по
одной). В мини-аппе — ГЛАВНОМ интерфейсе (docs/INTENT.md, замысел 3) —
этого не было вовсе: самая близкая выручка владельца не показывалась там,
где он работает (замыслы 7, 8, 9).

Правила подсистемы соблюдены дословно:
* Само ничего не уходит. Отправляет владелец, по одному, и только тем, кто
  написал первым (`sales_forgotten.send`).
* Поиск по своей переписке: Хранилище или свой аккаунт.
* Вопрос клиента расшифровывается только для владельца этих строк.

* `GET  /api/miniapp/forgotten` — итог, список ждущих и чем искать.
* `POST /api/miniapp/forgotten/scan` — поискать в Хранилище или в аккаунте.
* `POST /api/miniapp/forgotten/{lead_id}/send` — отправить готовый ответ.
* `POST /api/miniapp/forgotten/{lead_id}/skip` — убрать из списка.
"""
from __future__ import annotations

from aiohttp import web


def setup_routes(app: web.Application, pool) -> None:
    """Зарегистрировать маршруты «Забытых денег»."""
    from services import owner_reason as _owner_reason
    from services.mini_app_api import _err, _get_uid, _json_resp, log

    async def forgotten(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import sales_forgotten as _sf
        try:
            leads = await _sf.pending(pool, uid)
            summary = await _sf.summary(pool, uid)
            accounts = await _sf.accounts(pool, uid)
        except Exception as exc:
            log.exception("forgotten uid=%d", uid)
            return _owner_reason.response(exc)
        return _json_resp({
            "summary": summary,
            "leads": leads,
            "accounts": [{"id": int(a["id"]),
                          "label": a.get("phone") or a.get("first_name") or str(a["id"])}
                         for a in accounts],
            "sends_per_day": _sf.SENDS_PER_DAY,
        })

    async def scan(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            return _err("Ожидается объект с источником поиска", 400)
        src = body.get("source")
        from services import sales_forgotten as _sf
        if src == "vault":
            try:
                found = await _sf.scan_vault(pool, uid)
            except Exception as exc:
                log.exception("forgotten scan vault uid=%d", uid)
                return _owner_reason.response(exc)
            return _json_resp({"found": int(found), "source": "vault", "note": ""})
        if src != "account":
            return _err("Источник поиска: «vault» или «account»", 400)
        try:
            acc_id = int(body.get("account_id"))
        except (TypeError, ValueError):
            return _err("Не указан аккаунт, чью переписку читать", 400)
        # Чужой аккаунт читать нельзя: сверяем со списком, который подсистема
        # сама считает пригодным для чтения, а не с номером из тела запроса.
        try:
            mine = {int(a["id"]) for a in await _sf.accounts(pool, uid)}
        except Exception as exc:
            log.exception("forgotten scan accounts uid=%d", uid)
            return _owner_reason.response(exc)
        if acc_id not in mine:
            return _err("Этот аккаунт сейчас читать нельзя", 404)
        try:
            found, note = await _sf.scan_account(pool, uid, acc_id)
        except Exception as exc:
            log.exception("forgotten scan account uid=%d acc=%d", uid, acc_id)
            return _owner_reason.response(exc)
        return _json_resp({"found": int(found), "source": "account", "note": note or ""})

    async def send(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            lead_id = int(request.match_info["lead_id"])
        except (KeyError, TypeError, ValueError):
            return _err("Не указан клиент", 400)
        from services import sales_forgotten as _sf
        try:
            why = await _sf.send(pool, uid, lead_id)
        except Exception as exc:
            log.exception("forgotten send uid=%d lead=%d", uid, lead_id)
            return _owner_reason.response(exc)
        # Подсистема возвращает пустую строку, когда сообщение ушло, и причину
        # словами, когда нет. Причина — не ошибка сервера: экран показывает её
        # как есть («проверьте в чате, ушло ли»), а не как падение.
        if why:
            return _json_resp({"sent": False, "reason": why})
        return _json_resp({"sent": True, "reason": ""})

    async def skip(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            lead_id = int(request.match_info["lead_id"])
        except (KeyError, TypeError, ValueError):
            return _err("Не указан клиент", 400)
        from services import sales_forgotten as _sf
        try:
            ok = await _sf.mark(pool, uid, lead_id, "skipped")
        except Exception as exc:
            log.exception("forgotten skip uid=%d lead=%d", uid, lead_id)
            return _owner_reason.response(exc)
        if not ok:
            return _err("Этот клиент уже убран или ему уже ответили", 404)
        return _json_resp({"skipped": True})

    app.router.add_get("/api/miniapp/forgotten", forgotten)
    app.router.add_post("/api/miniapp/forgotten/scan", scan)
    app.router.add_post("/api/miniapp/forgotten/{lead_id}/send", send)
    app.router.add_post("/api/miniapp/forgotten/{lead_id}/skip", skip)
