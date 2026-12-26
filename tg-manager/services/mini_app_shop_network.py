"""Экран «Сеть магазинов» — маршруты мини-аппа (services/geo_shop_network.py).

Все ручки читают и пишут только данные владельца запроса: города, боты и каналы
его планов Гео-сети, его подписи городов и его публикации.
"""
from __future__ import annotations

from aiohttp import web


def setup_routes(app: web.Application, pool) -> None:
    from services import geo_shop_network as _gsn
    from services import owner_reason as _owner_reason
    from services.mini_app_api import _err, _get_uid, _json_resp, log

    async def _body(request):
        try:
            body = await request.json()
        except Exception:
            return None
        return body if isinstance(body, dict) else None

    def _keys(value):
        if not isinstance(value, list) or len(value) > _gsn.MAX_CITIES \
                or not all(isinstance(k, str) and 0 < len(k) <= 100 for k in value):
            return None
        return value

    async def network(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        raw = request.rel_url.query.get("persona_id") or ""
        try:
            pid = int(raw) if raw else None
        except ValueError:
            return _err("Неверная точка", 400)
        try:
            return _json_resp({"ok": True, **await _gsn.network(pool, uid, pid)})
        except Exception as exc:
            log.exception("shop network uid=%s", uid)
            return _owner_reason.response(exc)

    async def label(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        d = await _body(request)
        if d is None:
            return _err("Неверный запрос", 400)
        try:
            forms = await _gsn.set_label(pool, uid, str(d.get("key") or ""), str(d.get("nom") or ""),
                                         str(d.get("prep") or ""))
        except ValueError as e:
            return _err(str(e), 400)
        except Exception as exc:
            log.exception("shop network label uid=%s", uid)
            return _owner_reason.response(exc)
        return _json_resp({"ok": True, "forms": forms})

    async def posts(request):
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        d = await _body(request)
        keys = _keys((d or {}).get("keys"))
        if d is None or keys is None:
            return _err("Неверный список городов", 400)
        try:
            res = await _gsn.publish_link_posts(pool, uid, keys, str(d.get("text") or ""),
                                                dry_run=bool(d.get("dry_run")))
        except ValueError as e:
            return _err(str(e), 400)
        except Exception as exc:
            log.exception("shop network posts uid=%s", uid)
            return _owner_reason.response(exc)
        return _json_resp({"ok": True, **res})

    app.router.add_get("/api/miniapp/sales/network", network)
    app.router.add_post("/api/miniapp/sales/network/label", label)
    app.router.add_post("/api/miniapp/sales/network/posts", posts)
