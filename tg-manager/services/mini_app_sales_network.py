"""Мини-апп: экран «Сеть Infragram» для продавца — всё, что приводит покупателей из
сети, в одном месте и включается одной кнопкой.

Переключатели те же, что в /seller главного бота (services/seller_check, net_search,
join_lead). Здесь же — ссылка, по которой покупатели проверяют продавца, и что
нужно сделать в Telegram, чтобы менеджер отвечал в личке канала.
"""
from __future__ import annotations

from aiohttp import web

KEYS = ("published", "in_search", "join_lead")


async def state(pool, uid: int) -> dict:
    row = await pool.fetchrow(
        "SELECT published, in_search, join_lead FROM seller_public WHERE owner_id=$1", int(uid))
    flags = {k: bool(row[k]) if row else False for k in KEYS}
    stats = await pool.fetchrow(
        "SELECT count(*) FILTER (WHERE status='done') AS done, "
        "count(DISTINCT customer_chat_id) FILTER (WHERE status='done') AS buyers "
        "FROM bot_sales_orders WHERE owner_id=$1 AND created_at > now() - interval '180 days'",
        int(uid))
    shops = await pool.fetch(
        "SELECT p.id, p.name, mb.username, "
        "(SELECT count(*) FROM bot_sales_products pr WHERE pr.persona_id=p.id "
        " AND pr.is_active AND pr.in_stock) AS products "
        "FROM bot_sales_personas p JOIN managed_bots mb ON mb.bot_id=p.bot_id "
        "WHERE p.owner_id=$1 AND p.is_active ORDER BY p.id", int(uid))
    return {**flags, "done": int(stats["done"] or 0), "buyers": int(stats["buyers"] or 0),
            "shops": [{"id": int(s["id"]), "name": s["name"], "bot": s["username"] or "",
                       "products": int(s["products"] or 0)} for s in shops]}


async def set_flag(pool, uid: int, key: str, on: bool) -> None:
    if key not in KEYS:
        raise ValueError("Неизвестная настройка")
    from services import join_lead, net_search, seller_check
    setter = {"published": seller_check.set_published, "in_search": net_search.set_in_search,
              "join_lead": join_lead.set_enabled}[key]
    await setter(pool, uid, on)


def setup_routes(app: web.Application, pool) -> None:
    from services import owner_reason as _owner_reason
    from services.mini_app_api import _err, _get_uid, _json_resp, _resolve_bot_username, log

    async def get_network(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            data = await state(pool, uid)
            data["main_bot"] = await _resolve_bot_username()
            return _json_resp({"ok": True, **data})
        except Exception as exc:
            log.exception("sales network uid=%s", uid)
            return _owner_reason.response(exc)

    async def post_network(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            d = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        try:
            await set_flag(pool, uid, str(d.get("key") or ""), bool(d.get("on")))
            return _json_resp({"ok": True, **await state(pool, uid)})
        except ValueError as e:
            return _err(str(e), 400)
        except Exception as exc:
            log.exception("sales network set uid=%s", uid)
            return _owner_reason.response(exc)

    app.router.add_get("/api/miniapp/sales/infragram", get_network)
    app.router.add_post("/api/miniapp/sales/infragram", post_network)
