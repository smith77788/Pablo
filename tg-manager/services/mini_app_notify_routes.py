"""Каналы уведомлений о событиях ботов — маршруты мини-аппа.

GET    /api/miniapp/notify_routes            — маршруты, куда можно слать, боты
POST   /api/miniapp/notify_routes            — создать / изменить (id в теле)
DELETE /api/miniapp/notify_routes/{route_id} — удалить
POST   /api/miniapp/notify_routes/{route_id}/test — тестовое сообщение

Канал-приёмник — только тот, где ГЛАВНЫЙ бот админ и который этот владелец
подключил («Модератор чатов» пишет его в guard_chats при выдаче админки).
Чужой chat_id подставить нельзя: проверка по owner_id, плюс живой getChatMember.
"""
from __future__ import annotations

import asyncio
import os
import time

from aiohttp import web

# "u" — @username главного бота; "failed_at" — момент последней неудачи getMe.
_bot_username_cache: dict[str, object] = {}


async def _main_call(method: str, **params) -> dict:
    """Вызов Bot API главным ботом (без объекта aiogram в веб-процессе)."""
    import aiohttp

    from config import BOT_TOKEN
    from services import bot_api

    async with aiohttp.ClientSession() as http:
        return await bot_api._call(http, BOT_TOKEN, method, **params)


_USERNAME_RETRY_S = 300.0


async def _main_username() -> str:
    """@username главного бота для ссылки «добавить в канал».

    Сначала BOT_USERNAME из среды (без похода в Telegram), иначе getMe с
    кэшем. Неудача тоже запоминается — на пять минут: раньше её не
    запоминали, и пока Telegram не отвечал, КАЖДОЕ открытие экрана
    «Каналы уведомлений» ждало таймаут запроса (на стенде — 3 с на ответ).
    """
    env_u = os.getenv("BOT_USERNAME", "").lstrip("@").strip()
    if env_u:
        return env_u
    if "u" in _bot_username_cache:
        return _bot_username_cache["u"]
    failed_at = _bot_username_cache.get("failed_at")
    if failed_at and time.monotonic() - float(failed_at) < _USERNAME_RETRY_S:
        return ""
    try:
        me = (await _main_call("getMe")).get("result") or {}
    except Exception:
        me = {}
    if me.get("username"):
        _bot_username_cache.pop("failed_at", None)
        _bot_username_cache["u"] = me["username"]
        return me["username"]
    _bot_username_cache["failed_at"] = time.monotonic()
    return ""


def setup_routes(app: web.Application, pool) -> None:
    from services import bot_notify_routes as R
    from services.mini_app_api import _err, _get_uid, _json_resp, _safe_fetch, log

    async def _chats(uid: int) -> list[dict]:
        rows = await _safe_fetch(pool,
            """SELECT chat_id, max(title) AS title, max(username) AS username FROM (
                 SELECT chat_id, title, username FROM guard_chats WHERE owner_id=$1 AND is_active
                 UNION ALL
                 SELECT chat_id, chat_title AS title, NULL::text AS username
                 FROM bot_notify_routes WHERE owner_id=$1
               ) AS destinations GROUP BY chat_id ORDER BY title, chat_id
               LIMIT 1000""", uid)
        return [{"chat_id": int(r["chat_id"]),
                 "title": r.get("title") or (("@" + r["username"]) if r.get("username") else str(r["chat_id"]))}
                for r in rows]

    async def _bots(uid: int) -> list[dict]:
        rows = await _safe_fetch(pool,
            "SELECT bot_id, username, first_name FROM managed_bots "
            "WHERE added_by=$1 AND is_active ORDER BY bot_id LIMIT 1000", uid)
        return [{"bot_id": int(r["bot_id"]),
                 "title": ("@" + r["username"]) if r.get("username") else (r.get("first_name") or str(r["bot_id"]))}
                for r in rows]

    async def routes_get(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            routes = await R.list_routes(pool, uid)
        except Exception:
            log.exception("notify_routes list uid=%s", uid)
            return _err("Не удалось загрузить каналы уведомлений", 500)
        for r in routes:
            if r.get("updated_at") is not None:
                r["updated_at"] = r["updated_at"].isoformat()
        # Имя бота, чаты и боты независимы — разом, а не друг за другом.
        uname, chats, bots = await asyncio.gather(
            _main_username(), _chats(uid), _bots(uid))
        return _json_resp({
            "ok": True, "routes": routes, "chats": chats,
            "bots": bots, "events": R.EVENT_LABELS,
            "add_url": (f"https://t.me/{uname}?startchannel=notify&admin=post_messages+invite_users"
                        if uname else ""),
            "bot_username": uname,
        })

    async def routes_save(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        route, err = R.normalize(body if isinstance(body, dict) else {})
        if err:
            return _err(err, 400)
        chats = {c["chat_id"]: c["title"] for c in await _chats(uid)}
        if route["chat_id"] not in chats:
            return _err("Этот канал не подключён: добавьте в него бота администратором", 400)
        if route["bot_ids"] is not None:
            mine = {b["bot_id"] for b in await _bots(uid)} | {0}
            if not set(route["bot_ids"]) <= mine:
                return _err("В списке есть чужой или удалённый бот", 400)
        # Fail closed: a transport error is not permission to write into a chat.
        try:
            me_response = await _main_call("getMe")
            me = me_response.get("result") or {}
            if not me_response.get("ok") or not int(me.get("id") or 0):
                return _err("Не удалось проверить права бота. Попробуйте позже", 503)
            m = await _main_call("getChatMember", chat_id=route["chat_id"], user_id=int(me["id"]))
            res = m.get("result") or {}
            if not m.get("ok"):
                return _err("Не удалось проверить права бота в канале. Попробуйте позже", 503)
            if res.get("status") not in ("administrator", "creator") or res.get("can_post_messages") is False:
                return _err("У бота нет права публиковать в этом канале — выдайте «Публикация сообщений»", 400)
            actor = await _main_call("getChatMember", chat_id=route["chat_id"], user_id=uid)
            if not actor.get("ok"):
                return _err("Не удалось проверить ваши права в канале. Попробуйте позже", 503)
            if (actor.get("result") or {}).get("status") not in ("administrator", "creator"):
                return _err("Настраивать уведомления может только администратор канала", 403)
        except Exception:
            log.warning("notify_routes: права канала не проверены owner=%s", uid)
            return _err("Не удалось проверить права в канале. Попробуйте позже", 503)
        route_id = body.get("id")
        try:
            rid = await R.save_route(pool, uid, route, chats[route["chat_id"]],
                                     int(route_id) if route_id else None)
        except ValueError as e:
            return _err(str(e), 400)
        except Exception:
            log.exception("notify_routes save uid=%s", uid)
            return _err("Не удалось сохранить", 500)
        if not rid:
            return _err("Канал уведомлений не найден", 404)
        return _json_resp({"ok": True, "id": int(rid)})

    async def routes_delete(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            rid = int(request.match_info["route_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор", 400)
        if not await R.delete_route(pool, uid, rid):
            return _err("Канал уведомлений не найден", 404)
        return _json_resp({"ok": True})

    async def routes_test(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            rid = int(request.match_info["route_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор", 400)
        route = next((r for r in await R.list_routes(pool, uid) if int(r["id"]) == rid), None)
        if not route:
            return _err("Канал уведомлений не найден", 404)
        name = route.get("name") or "без названия"
        r = await _main_call(
            "sendMessage", chat_id=int(route["chat_id"]), parse_mode="HTML",
            text=("🔔 <b>Проверка канала уведомлений</b>\n"
                  f"Сюда будут приходить события сети «{_esc(name)}»."))
        if not r.get("ok"):
            msg = R.send_error_ru(Exception(str(r.get("description") or "")))
            await R._mark(pool, rid, msg)
            return _err(msg, 400)
        await R._mark(pool, rid, None)
        return _json_resp({"ok": True})

    app.router.add_get("/api/miniapp/notify_routes", routes_get)
    app.router.add_post("/api/miniapp/notify_routes", routes_save)
    app.router.add_delete("/api/miniapp/notify_routes/{route_id}", routes_delete)
    app.router.add_post("/api/miniapp/notify_routes/{route_id}/test", routes_test)


def _esc(s: str) -> str:
    import html
    return html.escape(s or "")
