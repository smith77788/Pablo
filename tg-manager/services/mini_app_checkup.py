"""Разбор открытого канала — маршруты мини-аппа.

«Пришлите @канал — получите разбор» жило только в боте (`/check`): что
мешает каналу расти, в какие часы его читают, какой пост сработал лучше и
три готовых поста в его стиле. В мини-аппе — ГЛАВНОМ интерфейсе
(docs/INTENT.md, замысел 3) — этого не было: ни разбора, ни истории
разборов, ни кнопки «веди канал сам» (замыслы 7, 8).

Границы подсистемы не меняются: читается только открытая веб-версия
`t.me/s/<канал>`, выводы делаются правилами, суточный предел разборов и
кэш свежести считает сама подсистема.

* `GET  /api/miniapp/checkups` — прошлые разборы владельца.
* `POST /api/miniapp/checkup` — разобрать канал по @имени или ссылке.
* `GET  /api/miniapp/checkup/{cid}` — один разбор со своими постами.
* `POST /api/miniapp/checkup/{cid}/posts` — дописать три поста.
* `POST /api/miniapp/checkup/{cid}/admin` — «веди канал сам».
"""
from __future__ import annotations

from aiohttp import web

LIST_CAP = 30


def setup_routes(app: web.Application, pool) -> None:
    """Зарегистрировать маршруты разбора канала."""
    from services import owner_reason as _owner_reason
    from services.mini_app_api import _err, _get_uid, _json_resp, _list_limit, log

    def _out(row: dict) -> dict:
        """Разбор наружу: без служебных полей и без чужого токена ссылки."""
        return {
            "id": int(row["id"]),
            "username": row.get("username") or "",
            "report": row.get("report") or {},
            "posts": row.get("posts") or [],
            "posts_status": row.get("posts_status") or "pending",
            "created_at": (row["created_at"].isoformat()
                           if row.get("created_at") else None),
            "wants_admin": bool(row.get("wants_admin_at")),
            "installed": bool(row.get("installed_at")),
        }

    async def checkups(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        limit = _list_limit(request, LIST_CAP, 100)
        from services import channel_checkup as _ck
        try:
            rows = await _ck.recent(pool, uid, limit)
        except Exception as exc:
            log.exception("checkups uid=%d", uid)
            return _owner_reason.response(exc)
        return _json_resp({
            "checkups": [_out(r) for r in rows],
            "daily_limit": _ck.DAILY_LIMIT,
        })

    async def checkup_make(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            return _err("Ожидается объект с именем канала", 400)
        from services import channel_checkup as _ck
        try:
            row = await _ck.make(pool, uid, body.get("username"))
        except _ck.CheckupError as exc:
            # Причина, написанная подсистемой для человека: «пришлите имя
            # открытого канала», «за сутки можно разобрать до 10». Это не
            # падение сервера, и владелец должен увидеть её словами.
            return _err(str(exc), 400)
        except Exception as exc:
            log.exception("checkup_make uid=%d", uid)
            return _owner_reason.response(exc)
        return _json_resp(_out(row))

    async def _mine(uid: int, request: web.Request):
        from services import channel_checkup as _ck
        try:
            cid = int(request.match_info["cid"])
        except (KeyError, TypeError, ValueError):
            return None, _err("Не указан разбор", 400)
        row = await _ck.get(pool, cid, uid)
        if not row:
            return None, _err("Разбор не найден", 404)
        return row, None

    async def checkup_one(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            row, bad = await _mine(uid, request)
        except Exception as exc:
            log.exception("checkup_one uid=%d", uid)
            return _owner_reason.response(exc)
        return bad or _json_resp(_out(row))

    async def checkup_posts(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import channel_checkup as _ck
        try:
            row, bad = await _mine(uid, request)
            if bad:
                return bad
            status, texts = await _ck.posts(pool, row)
        except Exception as exc:
            log.exception("checkup_posts uid=%d", uid)
            return _owner_reason.response(exc)
        # 'pending' — ИИ занят, допишет фоновый шаг; 'taken' — посты уже
        # записал параллельный вызов, их видно при следующем чтении разбора.
        return _json_resp({"posts_status": status, "posts": texts or []})

    async def checkup_admin(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import channel_checkup as _ck
        try:
            row, bad = await _mine(uid, request)
            if bad:
                return bad
            state, channel_id = await _ck.want_admin(pool, row)
        except Exception as exc:
            log.exception("checkup_admin uid=%d", uid)
            return _owner_reason.response(exc)
        return _json_resp({"state": state, "channel_id": channel_id})

    app.router.add_get("/api/miniapp/checkups", checkups)
    app.router.add_post("/api/miniapp/checkup", checkup_make)
    app.router.add_get("/api/miniapp/checkup/{cid}", checkup_one)
    app.router.add_post("/api/miniapp/checkup/{cid}/posts", checkup_posts)
    app.router.add_post("/api/miniapp/checkup/{cid}/admin", checkup_admin)
