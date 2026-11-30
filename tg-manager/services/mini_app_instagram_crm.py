"""Маршруты CRM Instagram; владельца определяет только сессия Infragram."""
from __future__ import annotations

import json
import logging
from functools import wraps

from aiohttp import web

from services import instagram as ig
from services import instagram_crm as crm

log = logging.getLogger(__name__)


async def _crm_body(request):
    raw = await request.read()
    if len(raw) > 1_100_000:
        raise ig.InstagramError("Слишком большой запрос CRM.")
    try:
        result = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise ig.InstagramError("Не удалось разобрать запрос CRM.") from None
    if not isinstance(result, dict):
        raise ig.InstagramError("Ожидается объект с полями запроса.")
    return result


def _query_int(request, key, default):
    raw = request.query.get(key)
    if raw is None:
        return default
    if len(raw) > 19 or not raw.isascii() or not raw.isdigit():
        raise ig.InstagramError("Неверный номер страницы или размер списка.")
    return int(raw)


def _query_filters(request):
    result = {}
    for field in ("account_id", "stage", "tag", "search", "priority"):
        value = request.query.get(field)
        if value:
            result[field] = value
    for field in ("unread", "opted_out", "overdue"):
        value = request.query.get(field)
        if value is not None and value != "":
            if value not in ("true", "false", "1", "0"):
                raise ig.InstagramError("Фильтр должен быть да или нет.")
            result[field] = value in ("true", "1")
    return result


def setup_routes(app, pool):
    from services.mini_app_api import _err, _get_uid, _json_resp, _owner_ru

    def crm_authenticated(handler):
        @wraps(handler)
        async def wrapped(request):
            uid = _get_uid(request)
            if not uid:
                return _err("Войдите в Infragram", 401)
            try:
                result = await handler(request, uid)
                return result if isinstance(result, web.StreamResponse) else _json_resp(result)
            except ig.InstagramError as exc:
                return _err(_owner_ru(exc.message), exc.status)
            except web.HTTPException:
                raise
            except Exception as exc:  # noqa: BLE001 — граница HTTP, секреты в лог не попадают
                log.error("Instagram CRM %s: %s", handler.__name__, type(exc).__name__)
                return _err("Не удалось выполнить действие CRM. Повторите позже.", 500)
        return wrapped

    @crm_authenticated
    async def instagram_crm_contacts(request, uid):
        return await crm.list_contacts(pool, uid, offset=_query_int(request, "offset", 0),
                                       limit=_query_int(request, "limit", 50), **_query_filters(request))

    @crm_authenticated
    async def instagram_crm_contact(request, uid):
        body = await _crm_body(request)
        thread_id = crm._id(body.pop("thread_id", None), "Контакт")
        return {"thread": await crm.update_contact(pool, uid, thread_id, body)}

    @crm_authenticated
    async def instagram_crm_activity(request, uid):
        return await crm.activity(pool, uid, crm._id(request.query.get("thread_id"), "Контакт"),
                                  before_id=request.query.get("before_id"), limit=_query_int(request, "limit", 50))

    @crm_authenticated
    async def instagram_crm_bulk(request, uid):
        body = await _crm_body(request)
        return await crm.bulk_update(pool, uid, body.get("thread_ids"), body.get("action"), body.get("value"))

    @crm_authenticated
    async def instagram_crm_import_preview(request, uid):
        body = await _crm_body(request)
        return await crm.preview_import(pool, uid, body.get("account_id"), body.get("csv"))

    @crm_authenticated
    async def instagram_crm_import_confirm(request, uid):
        body = await _crm_body(request)
        return await crm.import_contacts(pool, uid, body.get("account_id"), body.get("csv"), body.get("preview_hash"))

    @crm_authenticated
    async def instagram_crm_export(request, uid):
        ids = request.query.get("thread_ids")
        thread_ids = ids.split(",") if ids is not None else None
        text = await crm.export_contacts(pool, uid, thread_ids=thread_ids, **_query_filters(request))
        return web.Response(text=text, content_type="text/csv", charset="utf-8", headers={
            "Content-Disposition": 'attachment; filename="instagram-contacts.csv"',
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
        })

    @crm_authenticated
    async def instagram_crm_segments(request, uid):
        return {"segments": await crm.list_segments(pool, uid)}

    @crm_authenticated
    async def instagram_crm_segment_save(request, uid):
        body = await _crm_body(request)
        return {"segment": await crm.save_segment(pool, uid, body.get("name"), body.get("filters"), body.get("segment_id"))}

    @crm_authenticated
    async def instagram_crm_segment_delete(request, uid):
        body = await _crm_body(request)
        await crm.delete_segment(pool, uid, body.get("segment_id"))
        return {"ok": True}

    @crm_authenticated
    async def instagram_crm_segment_contacts(request, uid):
        return await crm.segment_contacts(pool, uid, request.query.get("segment_id"),
                                          offset=_query_int(request, "offset", 0), limit=_query_int(request, "limit", 50))

    app.router.add_get("/api/miniapp/instagram/crm/contacts", instagram_crm_contacts)
    app.router.add_post("/api/miniapp/instagram/crm/contact", instagram_crm_contact)
    app.router.add_get("/api/miniapp/instagram/crm/activity", instagram_crm_activity)
    app.router.add_post("/api/miniapp/instagram/crm/bulk", instagram_crm_bulk)
    app.router.add_post("/api/miniapp/instagram/crm/import_preview", instagram_crm_import_preview)
    app.router.add_post("/api/miniapp/instagram/crm/import", instagram_crm_import_confirm)
    app.router.add_get("/api/miniapp/instagram/crm/export", instagram_crm_export)
    app.router.add_get("/api/miniapp/instagram/crm/segments", instagram_crm_segments)
    app.router.add_post("/api/miniapp/instagram/crm/segments", instagram_crm_segment_save)
    app.router.add_post("/api/miniapp/instagram/crm/segments/delete", instagram_crm_segment_delete)
    app.router.add_get("/api/miniapp/instagram/crm/segments/contacts", instagram_crm_segment_contacts)
