"""Открытый адрес посредника сделки для ИИ-агентов покупателей.

Без входа: агент приходит сам, как покупатель в магазин. Защита — точка сама
включает посредника, лимит запросов с адреса, тело запроса до 2 КБ и одна
печать на товар в сутки (services/deal_mediator). Ответы — JSON на английском:
их читают агенты, а человек видит итог в Telegram по-русски.
"""
from __future__ import annotations

import json
import logging

from aiohttp import web

from services import deal_mediator as dm
from services.security import _client_ip, check_rate_limit

log = logging.getLogger(__name__)

MAX_BODY = 2048
RATE = 20                     # запросов в минуту с одного адреса


def _j(data: dict, status: int = 200) -> web.Response:
    return web.json_response(data, status=status,
                             dumps=lambda d: json.dumps(d, ensure_ascii=False))


def setup_routes(app: web.Application, pool) -> None:
    async def _gate(request):
        if not await check_rate_limit(request, max_requests=RATE, window=60):
            return None, _j({"error": "too many requests: wait a minute"}, 429)
        p = await dm.point(pool, request.match_info.get("bot", ""))
        if not p:
            return None, _j({"error": "this seller does not accept agent deals"}, 404)
        return p, None

    async def _body(request):
        if (request.content_length or 0) > MAX_BODY:
            return None
        try:
            d = json.loads((await request.content.read(MAX_BODY + 1))[:MAX_BODY + 1] or b"{}")
        except Exception:
            return None
        return d if isinstance(d, dict) else None

    def _caller(request) -> str:
        from config import BOT_TOKEN
        return dm.caller_key(_client_ip(request), BOT_TOKEN)

    async def deal_offer(request):
        p, err = await _gate(request)
        if err:
            return err
        return _j(await dm.offer(pool, p))

    async def deal_seal(request):
        p, err = await _gate(request)
        if err:
            return err
        d = await _body(request)
        pid = dm.parse_int((d or {}).get("product_id"), 1, 2**62)
        qty = dm.parse_int((d or {}).get("qty", 1), 1, dm.MAX_QTY)
        if pid is None or qty is None:
            return _j({"error": "send JSON {product_id, qty}: integers, qty 1..1000"}, 400)
        try:
            res = await dm.seal(pool, p, _caller(request), pid, qty)
        except Exception:
            log.exception("deal_mediator: seal")
            return _j({"error": "server error: try again later"}, 500)
        return _j(res, 400 if "error" in res else 200)

    async def deal_bid(request):
        p, err = await _gate(request)
        if err:
            return err
        d = await _body(request) or {}
        sid = d.get("seal_id")
        mx = dm.parse_int(d.get("max_unit_cents"), 0, 2**62)
        if not isinstance(sid, str) or not sid or len(sid) > 64 or mx is None:
            return _j({"error": "send JSON {seal_id, max_unit_cents}: max in minor units"}, 400)
        try:
            res = await dm.bid(pool, p, _caller(request), sid, mx)
        except Exception:
            log.exception("deal_mediator: bid")
            return _j({"error": "server error: try again later"}, 500)
        return _j(res, 400 if "error" in res else 200)

    app.router.add_get("/deal/{bot}/offer", deal_offer)
    app.router.add_post("/deal/{bot}/seal", deal_seal)
    app.router.add_post("/deal/{bot}/bid", deal_bid)
