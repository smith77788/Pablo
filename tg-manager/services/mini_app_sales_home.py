"""Главный экран продаж, команда и база знаний — маршруты мини-аппа.

Раньше команда продаж и Куратор знаний жили только в скрытых командах бота
(/team, /knowledge): в меню их нет, и владелец о них не узнавал. Здесь те же
сервисы (services/sales_team, services/sales_curator) открыты экранам
мини-аппа. Права проверяют сами сервисы: владелец или его администратор.
"""
from __future__ import annotations

from aiohttp import web

KB_PAGE = 20


def setup_routes(app: web.Application, pool) -> None:
    from services import sales_curator as _cur
    from services import sales_home as _sh
    from services import sales_market as _mk
    from services import sales_team as _st
    from services import owner_reason as _owner_reason
    from services.mini_app_api import (
        _err,
        _get_uid,
        _json_resp,
        _resolve_bot_username,
        log,
    )

    async def _body(request):
        try:
            d = await request.json()
        except Exception:
            return None
        return d if isinstance(d, dict) else None

    async def home(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            return _json_resp(await _sh.home(pool, uid))
        except Exception as exc:
            log.exception("sales home owner=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать сводку продаж.")

    async def team(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        members = await _st.list_members(pool, uid)
        return _json_resp({
            "members": [{"user_id": int(m["user_id"]), "role": m["role"],
                         "role_label": _st.ROLES.get(m["role"], m["role"]),
                         "name": m.get("name") or "", "on_shift": bool(m["on_shift"])}
                        for m in members],
            "roles": [{"key": k, "label": v} for k, v in _st.ROLES.items()]})

    async def team_invite(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        d = await _body(request)
        role = str((d or {}).get("role") or "")
        if role not in _st.ROLES:
            return _err("Выберите роль: администратор, менеджер или оператор", 400)
        bot_username = await _resolve_bot_username()
        if not bot_username:
            return _err("Ссылка сейчас не создаётся: попробуйте через минуту", 503)
        try:
            code = await _st.create_invite(pool, uid, uid, role)
        except _st.TeamError as e:
            return _err(str(e), 403)
        return _json_resp({"link": _st.invite_link(bot_username, code),
                           "role_label": _st.ROLES[role]})

    async def team_remove(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            member = int(request.match_info["member"])
        except ValueError:
            return _err("Неверный запрос", 400)
        try:
            ok = await _st.remove_member(pool, uid, uid, member)
        except _st.TeamError as e:
            return _err(str(e), 403)
        if not ok:
            return _err("Такого человека в команде нет: обновите список", 404)
        return _json_resp({"ok": True})

    async def knowledge(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        items = await _cur.pending(pool, uid, limit=KB_PAGE)
        for it in items:
            it["source_label"] = _cur.SOURCE_LABEL.get(it.get("source"), "")
        return _json_resp({"items": items, "counts": await _cur.counts(pool, uid)})

    async def knowledge_decide(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        d = await _body(request)
        try:
            cid = int(request.match_info["cid"])
        except ValueError:
            return _err("Неверный запрос", 400)
        action = (d or {}).get("action")
        if action == "reject":
            ok = await _cur.reject(pool, uid, cid, uid)
        elif action == "approve":
            answer = d.get("answer")
            try:
                ok = await _cur.approve(pool, uid, cid, uid,
                                        str(answer) if answer is not None else None)
            except ValueError as e:
                return _err(str(e), 400)
        else:
            return _err("Действие: одобрить или отклонить", 400)
        if not ok:
            return _err("Этот вопрос уже разобран: обновите список", 404)
        return _json_resp({"ok": True, "counts": await _cur.counts(pool, uid)})

    async def market(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            return _json_resp(await _mk.market(pool, uid))
        except Exception as exc:
            log.exception("sales market owner=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать спрос по городу.")

    async def market_set(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        d = await _body(request)
        if d is None:
            return _err("Неверный запрос: обновите экран и попробуйте снова", 400)
        try:
            return _json_resp(await _mk.set_share(pool, uid, bool(d.get("on")),
                                                  str(d.get("city") or "")))
        except ValueError as e:
            return _err(str(e), 400)

    app.router.add_get("/api/miniapp/sales/market", market)
    app.router.add_post("/api/miniapp/sales/market", market_set)
    app.router.add_get("/api/miniapp/sales/home", home)
    app.router.add_get("/api/miniapp/sales/team", team)
    app.router.add_post("/api/miniapp/sales/team/invite", team_invite)
    app.router.add_delete("/api/miniapp/sales/team/{member}", team_remove)
    app.router.add_get("/api/miniapp/sales/knowledge", knowledge)
    app.router.add_post("/api/miniapp/sales/knowledge/{cid}", knowledge_decide)
