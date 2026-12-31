"""SEO-пульс бота — в мини-аппе (S3, модуль seo).

В боте у SEO-анализа бота и канала была кнопка «📜 История»: каждая проверка
пишется в seo_score_history, а история показывает оценки со стрелкой
«выросло / упало». В мини-аппе SEO-советник разбирал только то, что владелец
впишет руками, и ничего не сохранял — истории там не было вовсе, а проверка
настоящего бота жила только в боте.

Здесь две ручки:

* ``POST /api/miniapp/seo/bot/{bot_id}/check`` — та же проверка, что «🔍 SEO»
  у бота в боте: имя, описание, краткое описание и команды берём у Telegram,
  аудиторию — из bot_users, оценку считает тот же ``_seo_score``. Итог пишется
  в ту же историю, так что бот и мини-апп видят одни проверки.
* ``GET /api/miniapp/seo/history?type=bot|channel&id=N`` — история проверок
  объекта с разницей к прошлой проверке.

Новое по сравнению с ботом — «что изменилось»: советы прошлой проверки, которых
больше нет, — это исправленное, а новые советы — то, что появилось. Владелец
видит не только число, но и за что оно выросло или упало.
"""
from __future__ import annotations

import json

from aiohttp import web

from services import owner_reason as _owner_reason

TYPES = ("bot", "channel")
HISTORY_MAX = 30
# В боте SEO-анализ и история открыты с тарифа Starter — здесь тот же порог.
MIN_PLAN = "starter"


def parse_tips(raw) -> list[str]:
    """Советы из tips_json. Битая или чужая запись — пустой список, не сбой."""
    if not raw:
        return []
    try:
        val = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return []
    if not isinstance(val, list):
        return []
    return [str(t) for t in val if isinstance(t, str) and t.strip()]


def summarize(rows) -> dict:
    """История от новой проверки к старой → ответ экрана.

    У каждой проверки — разница к предыдущей (``delta``; у самой старой её
    нет). Наверху — последняя оценка, лучшая и худшая, и что изменилось между
    двумя последними проверками: какие советы ушли (исправлено) и какие
    появились.
    """
    checks = []
    for r in rows:
        checks.append({
            "score": int(r["score"]),
            "checked_at": r["checked_at"].isoformat() if r["checked_at"] else None,
            "tips": parse_tips(r["tips_json"]),
        })
    for i, c in enumerate(checks):
        older = checks[i + 1] if i + 1 < len(checks) else None
        c["delta"] = c["score"] - older["score"] if older else None
    out: dict = {"checks": checks, "count": len(checks)}
    if not checks:
        out.update(latest=None, best=None, worst=None, fixed=[], appeared=[])
        return out
    scores = [c["score"] for c in checks]
    out.update(latest=checks[0]["score"], best=max(scores), worst=min(scores))
    if len(checks) > 1:
        now, before = set(checks[0]["tips"]), set(checks[1]["tips"])
        out["fixed"] = [t for t in checks[1]["tips"] if t not in now]
        out["appeared"] = [t for t in checks[0]["tips"] if t not in before]
    else:
        out["fixed"], out["appeared"] = [], []
    return out


def setup_routes(app: web.Application, pool) -> None:
    from services.mini_app_api import _err, _get_uid, _json_resp, log

    async def _plan_ok(uid: int) -> bool:
        from bot.utils.subscription import require_plan
        return await require_plan(pool, uid, MIN_PLAN)

    async def _history(uid: int, etype: str, eid: int, limit: int) -> dict:
        from database import db as _db
        rows = await _db.get_seo_score_history(pool, uid, etype, eid, limit=limit)
        return summarize(rows)

    async def seo_history(request: web.Request) -> web.Response:
        """История SEO-проверок бота или канала владельца."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        etype = str(request.query.get("type") or "bot")
        if etype not in TYPES:
            return _err("Тип объекта — bot или channel", 400)
        from services.mini_app_api import _list_limit
        try:
            eid = int(request.query.get("id") or 0)
        except ValueError:
            return _err("Номер объекта — целое число", 400)
        if eid <= 0:
            return _err("Не указан объект", 400)
        limit = _list_limit(request, 10, HISTORY_MAX)
        try:
            if not await _plan_ok(uid):
                return _json_resp({"locked": True, "min_plan": MIN_PLAN, "type": etype,
                                   "id": eid, **summarize([])})
            return _json_resp({"type": etype, "id": eid,
                               **await _history(uid, etype, eid, limit)})
        except Exception as exc:  # noqa: BLE001 — граница маршрута
            log.exception("seo_history uid=%d type=%s id=%d", uid, etype, eid)
            return _owner_reason.response(exc, fallback="Не удалось загрузить историю SEO-проверок")

    async def seo_bot_check(request: web.Request) -> web.Response:
        """Проверить SEO бота сейчас — так же, как кнопка «🔍 SEO» в боте."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            bot_id = int(request.match_info["bot_id"])
        except (KeyError, ValueError):
            return _err("Неверный номер бота", 400)
        import asyncio

        import aiohttp
        from database import db as _db

        from services import bot_api
        from services.mini_app_api import _user_can_use_bot
        try:
            if not await _plan_ok(uid):
                return _err("SEO-проверка бота доступна с тарифа Starter", 403)
            # Доступ — той же калиткой, что у остальных ручек бота: свой, из
            # экосистемы или пространства; ошибка базы доступ закрывает.
            if not await _user_can_use_bot(pool, uid, bot_id):
                return _err("Бот не найден или выключен", 404)
            bot = await _db.get_bot(pool, bot_id, uid)
        except Exception as exc:  # noqa: BLE001 — граница маршрута
            log.exception("seo_bot_check get_bot uid=%d bot=%d", uid, bot_id)
            return _owner_reason.response(exc, fallback="Не удалось загрузить бота")
        if not bot:
            return _err("Бот не найден или выключен", 404)
        token = bot["token"]
        try:
            async with aiohttp.ClientSession() as sess:
                name, description, short_desc, commands = await asyncio.gather(
                    bot_api.get_my_name(sess, token),
                    bot_api.get_my_description(sess, token),
                    bot_api.get_my_short_description(sess, token),
                    bot_api.get_my_commands(sess, token),
                    return_exceptions=True,
                )
        except Exception as exc:  # noqa: BLE001 — граница маршрута
            log.exception("seo_bot_check telegram uid=%d bot=%d", uid, bot_id)
            return _owner_reason.response(exc, fallback="Telegram не ответил о профиле бота")
        # Как в боте: недоступное поле считается пустым, а не роняет проверку.
        if isinstance(name, BaseException):
            name = bot.get("first_name") or ""
        if isinstance(description, BaseException):
            description = ""
        if isinstance(short_desc, BaseException):
            short_desc = ""
        if isinstance(commands, BaseException):
            commands = []
        from bot.handlers.seo import _seo_score
        try:
            audience = int(await pool.fetchval(
                "SELECT COUNT(*) FROM bot_users WHERE bot_id=$1", bot_id) or 0)
            score, tips = _seo_score(name or "", description or "", short_desc or "",
                                     list(commands or []), audience,
                                     username=bot.get("username") or "")
            await _db.save_seo_score(pool, owner_id=uid, entity_type="bot",
                                     entity_id=bot_id, score=score, tips=tips)
            hist = await _history(uid, "bot", bot_id, 10)
        except Exception as exc:  # noqa: BLE001 — граница маршрута
            log.exception("seo_bot_check uid=%d bot=%d", uid, bot_id)
            return _owner_reason.response(exc, fallback="Не удалось проверить SEO бота")
        return _json_resp({"type": "bot", "id": bot_id, "score": score, "tips": tips,
                           "audience": audience, **hist})

    app.router.add_get("/api/miniapp/seo/history", seo_history)
    app.router.add_post("/api/miniapp/seo/bot/{bot_id}/check", seo_bot_check)
