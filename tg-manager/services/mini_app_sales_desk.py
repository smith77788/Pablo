"""Пульт продаж в мини-аппе: диалоги, которые бот-продавец передал человеку.

В боте у уведомления о передаче были кнопки «🙋 Взять диалог» и «↩️ Вернуть
боту», а ответ клиенту уходил «ответом на сообщение» (bot/handlers/sales_desk.py,
bot/handlers/relay.py). В мини-аппе этих диалогов не было видно вовсе. Здесь те
же функции services/sales_desk: права (владелец бота или его команда продаж)
проверяет сам сервис запросом, кнопка несёт только бота и клиента.

GET  /api/miniapp/sales/desk                          — диалоги у людей
POST /api/miniapp/sales/desk/{bot_id}/{chat_id}/take   — забрать себе: бот молчит
POST /api/miniapp/sales/desk/{bot_id}/{chat_id}/return — вернуть боту
POST /api/miniapp/sales/desk/{bot_id}/{chat_id}/reply  — {text}: ответ клиенту от имени бота

Ответ отсюда — только для бота-продавца (bot_id > 0): сообщение этого бота
через Bot API. Клиентов менеджера на аккаунте здесь нет: их видно и им отвечают
в разделе аккаунта.
"""
from __future__ import annotations

from typing import Optional

from aiohttp import web

LIMIT = 50
TEXT_MAX = 4000
_PREVIEW = 300

# Диалоги у людей по ботам, где спрашивающий — владелец или в его команде
# (то же условие, что services/sales_desk._CAN_ACT).
_LIST_SQL = """
SELECT d.bot_id, d.customer_chat_id, d.handed_off_at, d.last_at, d.assigned_user_id, d.history,
       mb.username AS bot_username, mb.first_name AS bot_first_name,
       bu.username, bu.first_name, bu.last_name
  FROM bot_sales_dialogs d
  JOIN managed_bots mb ON mb.bot_id = d.bot_id
  LEFT JOIN bot_users bu ON bu.bot_id = d.bot_id AND bu.user_id = d.customer_chat_id
 WHERE d.handed_off
   AND (mb.added_by = $1 OR EXISTS (SELECT 1 FROM sales_team t
                                     WHERE t.owner_id = mb.added_by AND t.user_id = $1))
 ORDER BY d.last_at DESC
 LIMIT $2
"""


def row_view(r: dict, me: int) -> dict:
    """Строка списка для мини-аппа. ЧИСТАЯ."""
    from services import sales_desk as sd

    def iso(v):
        return v.isoformat() if v is not None and hasattr(v, "isoformat") else None
    assigned = r.get("assigned_user_id")
    return {"bot_id": int(r["bot_id"]), "chat_id": int(r["customer_chat_id"]),
            "bot": sd.bot_label({"username": r.get("bot_username"),
                                 "first_name": r.get("bot_first_name")}, int(r["bot_id"])),
            "client": sd.who({"username": r.get("username"), "first_name": r.get("first_name"),
                              "last_name": r.get("last_name")}, int(r["customer_chat_id"])),
            "last": sd.last_customer_text(r.get("history"))[:_PREVIEW],
            "handed_off_at": iso(r.get("handed_off_at")), "last_at": iso(r.get("last_at")),
            "mine": assigned is not None and int(assigned) == int(me),
            "taken": assigned is not None}


def clean_text(raw) -> tuple[Optional[str], Optional[str]]:
    """Текст ответа → (текст, ошибка по-русски). ЧИСТАЯ."""
    text = str(raw or "").strip()
    if not text:
        return None, "Напишите ответ клиенту"
    if len(text) > TEXT_MAX:
        return None, f"Слишком длинный ответ: больше {TEXT_MAX} знаков"
    return text, None


def setup_routes(app: web.Application, pool) -> None:
    from services import owner_reason as _owner_reason
    from services import sales_desk as sd
    from services.mini_app_api import _err, _get_uid, _json_resp, log

    def _ids(request: web.Request):
        try:
            bot_id = int(request.match_info["bot_id"])
            chat_id = int(request.match_info["chat_id"])
        except (KeyError, ValueError):
            return None, None
        return (bot_id, chat_id) if bot_id > 0 and chat_id != 0 else (None, None)

    async def desk(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            rows = await pool.fetch(_LIST_SQL, int(uid), LIMIT)
            return _json_resp({"dialogs": [row_view(dict(r), uid) for r in rows],
                               "limit": LIMIT, "auto_return_hours": sd.AUTO_RETURN_HOURS})
        except Exception as exc:
            log.exception("sales_desk list uid=%s", uid)
            return _owner_reason.response(exc)

    async def take(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        bot_id, chat_id = _ids(request)
        if not bot_id:
            return _err("Неверный диалог", 400)
        try:
            if not await sd.take_dialog(pool, uid, bot_id, chat_id):
                return _err("Этот диалог не найден среди ваших ботов", 404)
            return _json_resp({"ok": True})
        except Exception as exc:
            log.exception("sales_desk take uid=%s bot=%s", uid, bot_id)
            return _owner_reason.response(exc)

    async def back(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        bot_id, chat_id = _ids(request)
        if not bot_id:
            return _err("Неверный диалог", 400)
        try:
            ok = await sd.return_to_bot(pool, uid, bot_id, chat_id)
            return _json_resp({"ok": True, "returned": bool(ok)})
        except Exception as exc:
            log.exception("sales_desk return uid=%s bot=%s", uid, bot_id)
            return _owner_reason.response(exc)

    async def reply(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        bot_id, chat_id = _ids(request)
        if not bot_id:
            return _err("Неверный диалог", 400)
        try:
            body = await request.json()
        except Exception:
            body = {}
        text, error = clean_text((body or {}).get("text"))
        if error:
            return _err(error, 400)
        try:
            owner = await pool.fetchval(
                "SELECT mb.added_by FROM managed_bots mb WHERE mb.bot_id = $2 AND "
                "(mb.added_by = $1 OR EXISTS (SELECT 1 FROM sales_team t "
                " WHERE t.owner_id = mb.added_by AND t.user_id = $1))", int(uid), bot_id)
            if not owner:
                return _err("Этот диалог не найден среди ваших ботов", 404)
            import aiohttp
            async with aiohttp.ClientSession() as http:
                why = await sd.deliver_staff_text(pool, http, None, int(owner), bot_id, chat_id, text)
            if why:
                return _err(why, 409)
            return _json_resp({"ok": True})
        except Exception as exc:
            log.exception("sales_desk reply uid=%s bot=%s", uid, bot_id)
            return _owner_reason.response(exc)

    app.router.add_get("/api/miniapp/sales/desk", desk)
    app.router.add_post("/api/miniapp/sales/desk/{bot_id}/{chat_id}/take", take)
    app.router.add_post("/api/miniapp/sales/desk/{bot_id}/{chat_id}/return", back)
    app.router.add_post("/api/miniapp/sales/desk/{bot_id}/{chat_id}/reply", reply)
