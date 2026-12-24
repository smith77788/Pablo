"""Новые пользователи и виртуальный менеджер — экран «Лиды» мини-аппа.

GET    /api/miniapp/leads                      — менеджер, сводка, люди, шаблоны
POST   /api/miniapp/leads/templates            — свой шаблон {title?, body}
DELETE /api/miniapp/leads/templates/{tpl_id}   — удалить свой шаблон

Всё в рамках владельца из initData: лиды, журнал и шаблоны читаются с
WHERE owner_id. Действия над человеком (CRM, стадия, заметка, напоминание, ⭐)
и выбор менеджера — services/mini_app_lead_actions.py; написать человеку — из
уведомления о нём.
"""
from __future__ import annotations

from aiohttp import web

_LEADS_LIMIT = 50


def setup_routes(app: web.Application, pool) -> None:
    from services import lead_desk as ld
    from services.mini_app_api import _err, _get_uid, _json_resp, log

    async def leads_get(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            mgr = await ld.get_manager(pool, uid)
            listening = bool(mgr) and await pool.fetchval(
                "SELECT listener_enabled FROM tg_accounts WHERE id = $1 AND owner_id = $2",
                int(mgr["account_id"]), uid)
            stats = await ld.stats(pool, uid, 7)
            replies = await pool.fetchval(
                "SELECT count(*) FROM lead_actions WHERE owner_id = $1 AND action = 'reply' "
                "AND created_at > now() - interval '7 days'", uid)
            rows = await pool.fetch(
                "SELECT id, tg_user_id, username, first_name, last_name, source_kind, "
                " source_title, status, replies, contact_id IS NOT NULL AS in_crm, "
                " last_event_at, last_inbound_at "
                "FROM user_leads WHERE owner_id = $1 "
                "ORDER BY GREATEST(last_event_at, COALESCE(last_inbound_at, last_event_at)) DESC "
                "LIMIT $2", uid, _LEADS_LIMIT)
            templates = await ld.list_templates(pool, uid)
        except Exception:
            log.exception("leads get uid=%s", uid)
            return _err("Не удалось загрузить лидов", 500)
        leads = [{
            "id": int(r["id"]),
            "tg_user_id": int(r["tg_user_id"]),
            "username": r["username"] or "",
            "name": " ".join(x for x in (r["first_name"], r["last_name"]) if x),
            "source": ld.KINDS.get(r["source_kind"] or "", ""),
            "source_title": r["source_title"] or "",
            "status": ld.STATUS_LABELS.get(r["status"] or "new", r["status"] or ""),
            "replies": int(r["replies"] or 0),
            "in_crm": bool(r["in_crm"]),
            "last_at": max(x for x in (r["last_event_at"], r["last_inbound_at"]) if x).isoformat(),
        } for r in rows or ()]
        return _json_resp({
            "manager": ({"label": ld.account_label(mgr), "listening": bool(listening)}
                        if mgr else None),
            "stats": {**{k: int(v or 0) for k, v in (stats.get("leads") or {}).items()},
                      "replies": int(replies or 0)},
            "leads": leads,
            "templates": [{"key": t["key"], "title": t["title"], "body": t["body"],
                           "custom": t["custom"],
                           "id": int(t["key"][1:]) if t["custom"] else None}
                          for t in templates],
            "templates_max": ld.TEMPLATES_MAX,
        })

    async def template_add(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Неверный запрос: нужен текст шаблона", 400)
        if not isinstance(body, dict):
            return _err("Неверный запрос: нужен текст шаблона", 400)
        try:
            res = await ld.add_template(pool, uid, str(body.get("body") or ""),
                                        str(body.get("title") or ""))
        except Exception:
            log.exception("leads template add uid=%s", uid)
            return _err("Не удалось сохранить шаблон", 500)
        if not res.get("ok"):
            return _err(res.get("error") or "Шаблон не сохранён", 400)
        return _json_resp({"ok": True, "id": res["id"]})

    async def template_delete(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            tid = int(request.match_info["tpl_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор шаблона", 400)
        try:
            ok = await ld.delete_template(pool, uid, tid)
        except Exception:
            log.exception("leads template delete uid=%s", uid)
            return _err("Не удалось удалить шаблон", 500)
        if not ok:
            return _err("Шаблон не найден", 404)
        return _json_resp({"ok": True})

    app.router.add_get("/api/miniapp/leads", leads_get)
    app.router.add_post("/api/miniapp/leads/templates", template_add)
    app.router.add_delete("/api/miniapp/leads/templates/{tpl_id}", template_delete)
