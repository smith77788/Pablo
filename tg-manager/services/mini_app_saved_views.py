"""Сохранённые виды списков ресурсов (schema_v314, saved_views).

Вид — набор фильтров, поиска и сортировки списка под именем: «Мёртвые RU»,
«Новые на прогреве», «Прокси без аккаунтов». При сотнях и тысячах ресурсов
один и тот же срез собирают по нескольку раз в день, и каждый раз — тапами
по чипам заново. Вид открывает его одним тапом.

Сервер параметры вида не толкует: это словарь, который экран сам
применяет к своему списку. Здесь — только владелец, вид списка, имя и
ограничение размера, чтобы в таблицу нельзя было сложить произвольный груз.
"""
from __future__ import annotations

import json
import logging
import math

from aiohttp import web

log = logging.getLogger(__name__)

KINDS = ("accounts", "bots", "channels", "proxies", "registry")
MAX_VIEWS = 30           # на вид списка у одного владельца
MAX_PARAMS_BYTES = 2000
NAME_MAX = 40
MAX_SAFE_INTEGER = 2**53 - 1


def clean_params(raw, query_limit=100) -> dict | None:
    """Параметры вида: плоский словарь строк, чисел и булевых значений."""
    if not isinstance(raw, dict):
        return None
    out = {}
    for k, v in list(raw.items())[:20]:
        if not isinstance(k, str) or len(k) > 32:
            continue
        if isinstance(v, bool) or v is None:
            out[k] = v
        elif isinstance(v, int) and abs(v) <= MAX_SAFE_INTEGER:
            out[k] = v
        elif isinstance(v, float) and math.isfinite(v):
            out[k] = v
        elif isinstance(v, str):
            out[k] = v[:query_limit if k == "q" else 100]
        else:
            return None
    try:
        payload = json.dumps(out, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (UnicodeError, ValueError):
        return None
    if len(payload) > MAX_PARAMS_BYTES or any(
        "\0" in key or isinstance(value, str) and "\0" in value
        for key, value in out.items()
    ):
        return None
    return out


def setup_routes(app: web.Application, pool) -> None:
    from services import owner_reason as _owner_reason
    from services.mini_app_api import _err, _get_uid, _json_resp

    async def views_list(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        kind = request.query.get("kind")
        if kind not in KINDS:
            return _err("Неизвестный список", 400)
        try:
            rows = await pool.fetch(
                "SELECT id, name, params FROM saved_views WHERE owner_id=$1 AND kind=$2 "
                "ORDER BY created_at, id", uid, kind)
        except Exception:
            log.debug("saved_views: список не прочитан uid=%s", uid, exc_info=True)
            return _err("Сохранённые виды временно недоступны", 503)
        out = []
        for r in rows:
            p = r["params"]
            if isinstance(p, str):
                try:
                    p = json.loads(p)
                except ValueError:
                    p = {}
            out.append({"id": int(r["id"]), "name": r["name"], "params": p or {}})
        return _json_resp({"views": out})

    async def views_save(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        if not isinstance(body, dict):
            return _err("Неверный запрос", 400)
        kind = body.get("kind")
        if kind not in KINDS:
            return _err("Неизвестный список", 400)
        raw_name = body.get("name")
        if not isinstance(raw_name, str) or not (name := raw_name.strip()[:NAME_MAX]):
            return _err("Назовите вид", 400)
        try:
            name.encode("utf-8")
        except UnicodeError:
            return _err("Неверное название вида", 400)
        if "\0" in name:
            return _err("Неверное название вида", 400)
        params = clean_params(body.get("params"), query_limit=120 if kind == "registry" else 100)
        if params is None:
            return _err("Неверные или слишком большие параметры вида", 400)
        try:
            async with pool.acquire() as conn:
                async with conn.transaction(isolation="read_committed"):
                    # The next statement gets a fresh snapshot after waiting for
                    # the previous save in this owner/list namespace to commit.
                    await conn.execute(
                        "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
                        f"saved_views:{uid}:{kind}",
                    )
                    quota = await conn.fetchrow(
                        "SELECT COUNT(*) AS total, bool_or(name=$3) AS existing "
                        "FROM saved_views WHERE owner_id=$1 AND kind=$2",
                        uid, kind, name)
                    if quota["total"] >= MAX_VIEWS and not quota["existing"]:
                        return _err(f"Не больше {MAX_VIEWS} видов на список", 400)
                    vid = await conn.fetchval(
                        "INSERT INTO saved_views(owner_id, kind, name, params) VALUES ($1,$2,$3,$4::jsonb) "
                        "ON CONFLICT (owner_id, kind, name) DO UPDATE SET params=EXCLUDED.params "
                        "RETURNING id", uid, kind, name, json.dumps(params, ensure_ascii=False))
        except Exception as exc:
            log.exception("saved_views: не сохранён uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Сохранённый вид не сохранён.")
        return _json_resp({"ok": True, "id": int(vid), "name": name, "params": params})

    async def views_update(request: web.Request) -> web.Response:
        """Переименовать вид или переписать его текущим срезом.

        Раньше вид можно было только создать и удалить. Переименовать —
        никак, а переписать — лишь набрав ПРЕЖНЕЕ имя точь-в-точь (сохранение
        перетирает одноимённый). Владелец с десятком видов этого не помнит и
        заводил второй вид рядом с первым.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            vid = int(request.match_info["view_id"])
            if not 0 < vid < 2**63:
                raise ValueError
        except (KeyError, ValueError):
            return _err("Неверный идентификатор", 400)
        try:
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        if not isinstance(body, dict):
            return _err("Неверный запрос", 400)
        name = None
        if "name" in body:
            raw_name = body.get("name")
            if not isinstance(raw_name, str) or not (name := raw_name.strip()[:NAME_MAX]):
                return _err("Назовите вид", 400)
            try:
                name.encode("utf-8")
            except UnicodeError:
                return _err("Неверное название вида", 400)
            if "\0" in name:
                return _err("Неверное название вида", 400)
        params = None
        if "params" in body:
            params = clean_params(body.get("params"))
            if params is None:
                return _err("Неверные или слишком большие параметры вида", 400)
        if name is None and params is None:
            return _err("Нечего менять: ни имени, ни среза", 400)
        try:
            async with pool.acquire() as conn:
                async with conn.transaction(isolation="read_committed"):
                    row = await conn.fetchrow(
                        "SELECT kind, name FROM saved_views WHERE id=$1 AND owner_id=$2",
                        vid, uid)
                    if row is None:
                        return _err("Вид не найден — возможно, он удалён", 404)
                    kind = row["kind"]
                    # Тот же замок, что и при сохранении: имя уникально в
                    # пределах владельца и списка, и проверять его надо под ним.
                    await conn.execute(
                        "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
                        f"saved_views:{uid}:{kind}",
                    )
                    if name is not None and name != row["name"]:
                        taken = await conn.fetchval(
                            "SELECT id FROM saved_views WHERE owner_id=$1 AND kind=$2 "
                            "AND name=$3 AND id<>$4", uid, kind, name, vid)
                        if taken is not None:
                            return _err("Вид с таким именем уже есть", 409)
                    updated = await conn.fetchrow(
                        "UPDATE saved_views SET name=COALESCE($3, name), "
                        "params=COALESCE($4::jsonb, params) "
                        "WHERE id=$1 AND owner_id=$2 RETURNING id, name, params",
                        vid, uid, name,
                        None if params is None
                        else json.dumps(params, ensure_ascii=False))
        except Exception as exc:
            log.exception("saved_views: не изменён uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Сохранённый вид не изменён.")
        if updated is None:
            return _err("Вид не найден — возможно, он удалён", 404)
        kept = updated["params"]
        # Колонка jsonb: битого JSON в ней не бывает, поэтому разбор без
        # глушителя — пустота на сбое доехала бы до владельца как факт.
        if isinstance(kept, str):
            kept = json.loads(kept)
        return _json_resp({"ok": True, "id": int(updated["id"]),
                           "name": updated["name"],
                           "params": kept if isinstance(kept, dict) else {}})

    async def views_delete(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            vid = int(request.match_info["view_id"])
            if not 0 < vid < 2**63:
                raise ValueError
        except (KeyError, ValueError):
            return _err("Неверный идентификатор", 400)
        try:
            deleted = await pool.fetchval(
                "DELETE FROM saved_views WHERE id=$1 AND owner_id=$2 RETURNING id", vid, uid)
        except Exception as exc:
            log.exception("saved_views: не удалён uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Сохранённый вид не удалён.")
        if deleted is None:
            return _err("Вид не найден", 404)
        return _json_resp({"ok": True})

    app.router.add_get("/api/miniapp/views", views_list)
    app.router.add_post("/api/miniapp/views", views_save)
    app.router.add_post("/api/miniapp/views/{view_id}/update", views_update)
    app.router.add_delete("/api/miniapp/views/{view_id}", views_delete)
