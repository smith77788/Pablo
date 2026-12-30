"""«Каталог по фото полки» (изобретение №11) — маршруты мини-аппа.

РАЗРЫВ. Снять полку и получить прайс можно было ТОЛЬКО в боте: фото в чат,
потом цены голосом. Владелец, который заводит точку в мини-аппе, упирался в
ручной ввод прайса — работа на вечер, на которой продавец и бросает запуск.

Границы здесь те же, что в боте, и сужены намеренно:
  * модель НЕ придумывает цены: `shelf_catalog.read_shelf` просит её назвать
    только предметы. Позиции заводятся выключенными и с нулевой ценой —
    товар без цены не продаётся ни при каком стечении обстоятельств;
  * цену ставит человек. В мини-аппе — руками по списку (голос остаётся в
    боте): со слуха новых товаров мы не заводим, чтобы оговорка не стала
    позицией прайса;
  * включаются ТОЛЬКО позиции с полки, ждущие цену: товар, который владелец
    выключил сам, отсюда не включится.
"""
from __future__ import annotations

from aiohttp import web

MAX_PHOTO_BYTES = 8 * 1024 * 1024


def setup_routes(app: web.Application, pool) -> None:
    from services import owner_reason as _owner_reason
    from services import shelf_catalog as _shelf
    from services.mini_app_api import _err, _get_uid, _json_resp, log

    async def _persona(uid, request: web.Request):
        """Персона владельца или None. Чужая персона не отличается от «нет»."""
        try:
            persona_id = int(request.match_info["persona_id"])
        except (KeyError, ValueError):
            return None, None
        # Владелец — в САМОМ запросе: проверка после чтения оставляла бы
        # чужую строку в руках у кода (tests/test_every_query_with_an_url_id…).
        row = await pool.fetchrow(
            "SELECT id, owner_id FROM bot_sales_personas"
            " WHERE id=$1 AND owner_id=$2", persona_id, uid)
        if not row or int(row["owner_id"]) != int(uid):
            return None, None
        return persona_id, row

    async def _photo_bytes(request: web.Request) -> bytes:
        """Фото из multipart-поля `file`. ValueError, если его нет или оно велико."""
        if not (request.content_type or "").startswith("multipart/"):
            raise ValueError("Фото не приложено.")
        reader = await request.multipart()
        async for part in reader:
            if part.name not in ("file", "photo"):
                continue
            blob = b""
            while True:
                chunk = await part.read_chunk()
                if not chunk:
                    break
                blob += chunk
                if len(blob) > MAX_PHOTO_BYTES:
                    raise ValueError("Фото больше 8 МБ. Снимите полку одним кадром.")
            return blob
        raise ValueError("Фото не приложено.")

    async def shelf_list(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        persona_id, _row = await _persona(uid, request)
        if not persona_id:
            return _err("Менеджер не найден", 404)
        try:
            rows = await _shelf.waiting(pool, persona_id)
        except Exception as exc:
            log.exception("shelf list owner=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать очередь с полки.")
        return _json_resp({
            "waiting": [{"product_id": int(r["product_id"]), "name": r["name"]}
                        for r in rows],
            "max_items": int(_shelf.MAX_ITEMS),
        })

    async def shelf_photo(request: web.Request) -> web.Response:
        """Фото полки → позиции БЕЗ цены и выключенные. Ничего не продаётся."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        persona_id, _row = await _persona(uid, request)
        if not persona_id:
            return _err("Менеджер не найден", 404)
        try:
            blob = await _photo_bytes(request)
        except ValueError as exc:
            return _err(str(exc), 400)
        if not blob:
            return _err("Фото пустое.", 400)
        try:
            names = await _shelf.read_shelf(blob, uid)
            added = await _shelf.add_drafts(pool, persona_id, uid, names)
            waiting = await _shelf.waiting(pool, persona_id)
        except Exception as exc:
            log.exception("shelf photo owner=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось разобрать фото полки.")
        return _json_resp({
            "added": [{"product_id": int(a["id"]), "name": a["name"]}
                      for a in added],
            "waiting": [{"product_id": int(r["product_id"]), "name": r["name"]}
                        for r in waiting],
            # Честно: пусто — значит пусто, «и ещё много» мы не пишем.
            "reason": ("" if names else
                       "На фото не удалось разобрать товары. Снимите полку "
                       "ближе, одним кадром — или введите прайс списком."),
        })

    async def shelf_prices(request: web.Request) -> web.Response:
        """Поставить цены и включить эти позиции. Решение владельца."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        persona_id, _row = await _persona(uid, request)
        if not persona_id:
            return _err("Менеджер не найден", 404)
        try:
            body = await request.json()
        except Exception:
            body = {}
        prices: dict[str, int] = {}
        for item in (body or {}).get("prices") or []:
            name = str((item or {}).get("name") or "").strip()
            try:
                cents = int((item or {}).get("price_cents") or 0)
            except (TypeError, ValueError):
                cents = 0
            if name and cents > 0:
                prices[name] = cents
        if not prices:
            return _err("Назовите цену хотя бы одной позиции.", 400)
        try:
            done = await _shelf.apply_prices(pool, persona_id, prices)
            waiting = await _shelf.waiting(pool, persona_id)
        except Exception as exc:
            log.exception("shelf prices owner=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось поставить цены.")
        if not done:
            # Ни одна позиция не включилась: писать «готово» нельзя.
            return _err("Ни одна позиция не включилась: проверьте названия.", 409)
        return _json_resp({
            "ok": True,
            "priced": int(done),
            "waiting": [{"product_id": int(r["product_id"]), "name": r["name"]}
                        for r in waiting],
        })

    app.router.add_get("/api/miniapp/sales/shelf/{persona_id}", shelf_list)
    app.router.add_post("/api/miniapp/sales/shelf/{persona_id}/photo", shelf_photo)
    app.router.add_post("/api/miniapp/sales/shelf/{persona_id}/prices", shelf_prices)
