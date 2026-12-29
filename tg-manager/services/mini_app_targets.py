"""Мини-апп: сколько целей возьмёт общий выбор (services/target_sets.py).

Экран выбора целей показывает число и первые имена ДО запуска, по тому же
решателю, который потом отдаст цели запуску. Разойтись числу на экране и
числу в операции негде.
"""
from __future__ import annotations

import json

from aiohttp import web

SAMPLE = 5
MAX_SELECT_BODY = 256 * 1024
# Поле запуска → вид целей. Запуск, который читает account_ids или
# channel_ids, получает общий выбор без единой правки в своём обработчике.
SELECT_FIELDS = (("account_select", "account", "account_ids"),
                 ("channel_select", "channel", "channel_ids"))
_middleware = getattr(web, "middleware", lambda fn: fn)


def make_middleware(pool, error_response, get_uid):
    """Подставить цели общего выбора вместо `<вид>_select` в теле запуска.

    Обработчик видит обычный список id, как от старого клиента, и проверяет
    его всеми своими правилами (потолки, права, план). Предпросмотр
    (services/op_preview.py) идёт по тому же обработчику и показывает число
    целей из того же решателя.
    """
    from services import target_sets

    @_middleware
    async def target_select_middleware(request: web.Request, handler):
        if request.method != "POST" or not request.path.startswith("/api/miniapp/") \
                or request.content_type != "application/json":
            return await handler(request)
        # Тело читаем, только если оно небольшое и длина известна заранее:
        # большое и потоковое тело встречает свой предохранитель размера
        # (с русским отказом) раньше нас, а выбор целей — это сотня байт.
        size = request.content_length
        if size is None or size > MAX_SELECT_BODY:
            return await handler(request)
        raw = await request.read()
        if not any(f'"{key}"'.encode() in raw for key, _, _ in SELECT_FIELDS):
            return await handler(request)
        try:
            body = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
            return await handler(request)
        if not isinstance(body, dict) or not any(k in body for k, _, _ in SELECT_FIELDS):
            return await handler(request)
        uid = get_uid(request)
        if not uid:
            return await handler(request)
        for key, kind, field in SELECT_FIELDS:
            if key not in body:
                continue
            if field in body:
                return error_response("Передайте либо выбор целей, либо список, но не оба", 400)
            try:
                ids = await target_sets.ids_from_body(pool, uid, body, kind)
            except target_sets.TargetSelectError as exc:
                return error_response(str(exc), 400)
            if not ids:
                # Пустой список у части старых обработчиков значит «все»
                # (`body.get(...) or []` и затем «если пусто — весь флот»).
                # Пустой выбор — это ноль целей, а не весь парк: запуск стоп.
                return error_response("В выборе нет ни одной цели", 400)
            body[field] = ids
            del body[key]
        # Тело уже прочитано, поэтому clone() недоступен (aiohttp запрещает
        # клонировать прочитанный запрос). Подменяем закешированные байты —
        # request.json()/text()/read() обработчика берут их отсюда.
        request._read_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")
        return await handler(request)

    return target_select_middleware



def setup_routes(app: web.Application, pool) -> None:
    from services import target_sets
    from services.mini_app_api import _err, _get_uid, _json_resp


    async def targets_resolve(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
            return _err("Некорректный запрос", 400)
        if not isinstance(body, dict):
            return _err("Некорректный запрос", 400)
        try:
            ids = await target_sets.resolve(pool, uid, body.get("select"))
        except target_sets.TargetSelectError as exc:
            return _err(str(exc), 400)
        kind = body["select"]["kind"]
        sample = []
        if ids:
            if kind == "account":
                rows = await pool.fetch(
                    "SELECT id, COALESCE(NULLIF(first_name,''), NULLIF(username,''), phone) AS name "
                    "FROM tg_accounts WHERE owner_id=$1 AND id = ANY($2::bigint[]) ORDER BY id LIMIT $3",
                    uid, ids[:SAMPLE], SAMPLE)
            else:
                rows = await pool.fetch(
                    "SELECT channel_id AS id, COALESCE(NULLIF(title,''), NULLIF(username,''), channel_id::text) AS name "
                    "FROM managed_channels WHERE owner_id=$1 AND channel_id = ANY($2::bigint[]) "
                    "ORDER BY channel_id LIMIT $3", uid, ids[:SAMPLE], SAMPLE)
            sample = [r["name"] for r in rows]
        return _json_resp({"kind": kind, "count": len(ids), "sample": sample})

    app.router.add_post("/api/miniapp/targets/resolve", targets_resolve)
