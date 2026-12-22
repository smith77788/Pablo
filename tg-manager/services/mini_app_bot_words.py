"""«Что пишут боту»: частые слова подписчиков в мини-аппе (эпик S3, паритет).

auto_responder на каждое входящее сообщение подключённого бота считает
слова (db.record_message_keywords → keyword_stats). Посмотреть их можно было
только в боте (SEO → Ключевые слова), причём бот брал номер бота из кнопки
без проверки владельца. Здесь — тот же список для своего бота: самые частые
слова, сколько всего разных слов и сообщений с ними. С тарифа Starter, как
в боте.

Там же — «Авто-теги по активности» (бот: Активность → Авто-теги): подписчики
бота получают тег activity:hot/warm/cold/lost по последнему визиту, и по этим
тегам можно делать рассылку и фильтр в CRM. В боте это тариф Enterprise и
номер бота из кнопки без проверки владельца; здесь — только свой бот, тот же
тариф, и один прогон на бота за раз.
"""
from __future__ import annotations

from aiohttp import web

MIN_PLAN = "starter"
TOP = 30
AUTOTAG_PLAN = "enterprise"
_autotag_busy: set[int] = set()


def setup_routes(app: web.Application, pool) -> None:
    from services.mini_app_api import _err, _get_uid, _json_resp, log

    async def bot_words(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Войдите в приложение", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, TypeError, ValueError):
            bot_id = 0
        if not 0 < bot_id <= 2**52:
            return _err("Неверный номер бота", 400)
        try:
            async with pool.acquire() as conn:
                bot = await conn.fetchrow(
                    "SELECT username, first_name FROM managed_bots "
                    "WHERE bot_id=$1 AND added_by=$2 AND deleted_at IS NULL", bot_id, uid)
                if not bot:
                    return _err("Бот не найден", 404)
                from bot.utils.subscription import require_plan
                if not await require_plan(pool, uid, MIN_PLAN):
                    return _json_resp({"bot": dict(bot), "locked": True, "min_plan": MIN_PLAN})
                rows = await conn.fetch(
                    "SELECT keyword, count, last_seen FROM keyword_stats WHERE bot_id=$1 "
                    "ORDER BY count DESC, keyword LIMIT $2", bot_id, TOP)
                summary = await conn.fetchrow(
                    "SELECT count(*) AS words, COALESCE(sum(count), 0) AS mentions "
                    "FROM keyword_stats WHERE bot_id=$1", bot_id)
        except Exception:  # noqa: BLE001 — граница маршрута
            log.exception("bot_words uid=%s bot=%s", uid, bot_id)
            return _err("Не удалось загрузить слова. Повторите позже.", 503)
        return _json_resp({
            "bot": dict(bot), "locked": False,
            "words": [{"word": r["keyword"], "count": int(r["count"] or 0),
                       "last_seen": r["last_seen"].isoformat() if r["last_seen"] else None} for r in rows],
            "total_words": int(summary["words"] or 0), "total_mentions": int(summary["mentions"] or 0),
        })

    async def bot_autotag(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Войдите в приложение", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, TypeError, ValueError):
            bot_id = 0
        if not 0 < bot_id <= 2**52:
            return _err("Неверный номер бота", 400)
        try:
            owns = await pool.fetchval(
                "SELECT 1 FROM managed_bots WHERE bot_id=$1 AND added_by=$2 AND deleted_at IS NULL",
                bot_id, uid)
            if not owns:
                return _err("Бот не найден", 404)
            from bot.utils.subscription import require_plan
            if not await require_plan(pool, uid, AUTOTAG_PLAN):
                return _json_resp({"ok": False, "locked": True, "min_plan": AUTOTAG_PLAN})
        except Exception:  # noqa: BLE001 — граница маршрута
            log.exception("bot_autotag check uid=%s bot=%s", uid, bot_id)
            return _err("Не удалось проверить бота. Повторите позже.", 503)
        if bot_id in _autotag_busy:
            return _err("Теги для этого бота уже расставляются", 409)
        _autotag_busy.add(bot_id)
        try:
            from database import db as _db
            segs = await _db.autotag_by_activity(pool, bot_id)
        except Exception:  # noqa: BLE001 — граница маршрута
            log.exception("bot_autotag uid=%s bot=%s", uid, bot_id)
            return _err("Не удалось расставить теги. Повторите позже.", 503)
        finally:
            _autotag_busy.discard(bot_id)
        return _json_resp({"ok": True, **{k: int(segs.get(k, 0) or 0) for k in ("hot", "warm", "cold", "lost", "total")}})

    app.router.add_get("/api/miniapp/bot/{bot_id}/words", bot_words)
    app.router.add_post("/api/miniapp/bot/{bot_id}/engagement/autotag", bot_autotag)
