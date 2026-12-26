"""Боты и аккаунты менеджера продаж одним списком — маршрут мини-аппа.

POST /api/miniapp/sales/persona/{pid}/targets
    {"bot_ids": [...], "account_ids": [...], "account_all_dms": …,
     "account_skip_contacts": …, "account_chats": [...]}
Списки — ровно то, что отмечено галочками: чего нет — снимаем. Ключ, которого
нет в теле, не трогаем (экран может прислать только ботов).
"""
from __future__ import annotations

from aiohttp import web


def setup_routes(app: web.Application, pool) -> None:
    from services import account_sales as _acs
    from services import bot_sales_persona as _bsp
    from services import owner_reason as _owner_reason
    from services import persona_targets as _pt
    from services.mini_app_api import _err, _get_uid, _json_resp, log

    async def set_targets(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            pid = int(request.match_info["pid"])
            d = await request.json()
            if not isinstance(d, dict):
                raise ValueError
            bots = d.get("bot_ids")
            accs = d.get("account_ids")
            bots = None if bots is None else [int(x) for x in bots]
            accs = None if accs is None else [int(x) for x in accs]
        except (KeyError, TypeError, ValueError):
            return _err("Неверный запрос", 400)
        p = await _bsp.get_persona(pool, pid)
        if not p or int(p["owner_id"]) != int(uid):
            return _err("Не найдено", 404)
        before = await _pt.targets(pool, pid)
        try:
            if bots is not None:
                if bots:
                    own = await pool.fetchval(
                        "SELECT count(*) FROM managed_bots WHERE bot_id = ANY($1::bigint[]) "
                        "AND added_by=$2", list(set(bots)), uid)
                    if int(own or 0) != len(set(bots)):
                        return _err("бот не найден или не ваш", 403)
                await _pt.set_bots(pool, pid, uid, bots)
            if accs is not None:
                scope = {k: d[k] for k in ("account_all_dms", "account_skip_contacts",
                                           "account_chats") if k in d}
                if "account_chats" in scope:
                    scope["account_chats"] = _acs.parse_chat_refs(scope["account_chats"])
                if await _pt.set_accounts(pool, pid, uid, accs, **scope) is None:
                    return _err("Аккаунт не найден, выключен или без сессии", 403)
        except ValueError as e:
            return _err(str(e), 400)
        except Exception as exc:
            log.exception("sales targets uid=%s pid=%s", uid, pid)
            return _owner_reason.response(exc)
        after = await _pt.targets(pool, pid)
        for a in set(before["account_ids"]) | set(after["account_ids"]):
            _acs.forget_account(a)
        return _json_resp({"ok": True, "targets": after})

    app.router.add_post("/api/miniapp/sales/persona/{pid}/targets", set_targets)
