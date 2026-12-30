"""«Настройка словами» (изобретение №27) — маршруты мини-аппа.

Правила вида «Заказы из Киева — Оле, крупные — мне» (services/word_rules)
жили ТОЛЬКО в скрытой команде бота `/rules`: в меню её нет, в мини-аппе — и
подавно, хотя мини-апп главный интерфейс (замысел 3). Владелец, который
ведёт продажи в приложении, не мог ни увидеть свои правила, ни добавить
новое, ни убрать мешающее.

Разбор фразы, проверка на прошлых заказах и порядок правил — ТЕ ЖЕ, что у
бота: здесь только разбор запроса, скоуп владельца и русские причины.
"""
from __future__ import annotations

from aiohttp import web


def setup_routes(app: web.Application, pool) -> None:
    from services import owner_reason as _owner_reason
    from services import word_rules as _wr
    from services.mini_app_api import _err, _get_uid, _json_resp, log

    async def _body(request):
        try:
            d = await request.json()
        except Exception:
            return {}
        return d if isinstance(d, dict) else {}

    async def _state(uid: int) -> dict:
        rules = await _wr.load(pool, uid)
        checks = [await _wr.check(pool, uid, r) for r in rules]
        members = await _wr.members_of(pool, uid)
        return {
            "rules": [{
                "index": i,
                "line": _wr.rule_line(r, c),
                "to": int(r.get("user_id") or 0),
                # «Поймало бы N из M прошлых заказов» — то же мерило, которым
                # правило проверяется при добавлении: без него правило
                # выглядит работающим, пока не придёт первый заказ.
                "hits": int(c.get("hits") or 0),
                "orders": int(c.get("total") or 0),
            } for i, (r, c) in enumerate(zip(rules, checks))],
            "max_rules": int(_wr.MAX_RULES),
            "team": [{"user_id": int(m["user_id"]), "name": m.get("name") or ""}
                     for m in members],
        }

    async def rules_get(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            return _json_resp(await _state(uid))
        except Exception as exc:
            log.exception("word rules owner=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать правила.")

    async def rules_add(request: web.Request) -> web.Response:
        """Добавить правило фразой. Непонятое НЕ выдаётся за сохранённое."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        text = str((await _body(request)).get("text") or "").strip()
        if not text:
            return _err("Напишите правило словами", 400)
        if len(text) > 500:
            return _err("Правило длиннее 500 знаков — разбейте на части", 400)
        try:
            rules = await _wr.load(pool, uid)
            if len(rules) >= _wr.MAX_RULES:
                return _err(
                    f"Правил уже {len(rules)} — это предел. Уберите лишнее "
                    f"и добавьте новое", 409)
            res = await _wr.add(pool, uid, text)
        except Exception as exc:
            log.exception("word rules add owner=%s", uid)
            return _owner_reason.response(
                exc, fallback="Правило не сохранилось.")
        if not res.get("saved"):
            # Ничего не понято — это НЕ успех: экран обязан показать, что
            # именно не разобрано, а не «готово».
            return _json_resp({"ok": False, "saved": 0,
                               "skipped": res.get("skipped") or [],
                               **await _state(uid)})
        return _json_resp({"ok": True, "saved": len(res["saved"]),
                           "skipped": res.get("skipped") or [],
                           **await _state(uid)})

    async def rules_delete(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            index = int(request.match_info["index"])
        except (KeyError, ValueError):
            return _err("Неверный номер правила", 400)
        try:
            gone = await _wr.remove(pool, uid, index)
        except Exception as exc:
            log.exception("word rules delete owner=%s index=%s", uid, index)
            return _owner_reason.response(exc, fallback="Правило не убрано.")
        if gone is None:
            return _err("Правило не найдено", 404)
        return _json_resp({"ok": True, **await _state(uid)})

    app.router.add_get("/api/miniapp/word_rules", rules_get)
    app.router.add_post("/api/miniapp/word_rules", rules_add)
    app.router.add_delete("/api/miniapp/word_rules/{index}", rules_delete)
