"""Attach explicitly selected managed channels to a Geo plan without touching Telegram."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from dataclasses import dataclass

from aiohttp import web

from services.geo_data import GEO_PRESETS, parse_custom_geo_list
from services.geo_selection import resolve_selection

log = logging.getLogger(__name__)
MAX_ROWS = 500

# Both entry points use the same predicate. A "free" channel has no observed
# Geo or Project mapping. This does not affect or transfer other memberships.
_FREE_CHANNEL = """
    m.owner_id=$1 AND m.type='channel'
    AND (m.is_creator IS TRUE OR m.is_admin IS TRUE)
    AND m.tg_blocked_at IS NULL AND m.tg_replaced_by IS NULL
    AND NOT EXISTS (
        SELECT 1 FROM global_presence_plans p
        JOIN global_presence_targets t ON t.plan_id=p.id
        WHERE p.owner_id=$1 AND p.status<>'cancelled'
          AND t.asset_type='channel' AND t.result_asset_id=m.channel_id
    )
    AND NOT EXISTS (
        SELECT 1 FROM network_instances p
        JOIN network_nodes n ON n.instance_id=p.id
        WHERE p.owner_id=$1 AND n.node_type='channel' AND n.ref_id=m.channel_id
    )
"""


EXISTING_ROLE = "__existing_channel"


async def lock_geo_inventory(conn, owner: int) -> None:
    """All Geo adoption modes serialize before rereading any channel assignment."""
    await conn.execute("SET LOCAL lock_timeout='4s'")
    await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1,0))",
                       f"geo-existing:{owner}")


async def lock_free_existing_channels(conn, owner: int, ids: list[int]) -> dict:
    available = await conn.fetch(
        f"""SELECT m.id,m.channel_id,m.title,m.username
              FROM managed_channels m WHERE m.id=ANY($2::int[]) AND {_FREE_CHANNEL}
             ORDER BY m.id FOR UPDATE OF m""",
        owner, ids,
    )
    return {r["id"]: r for r in available}


@dataclass(frozen=True)
class Assignment:
    geo: dict
    managed_id: int


def _managed_id(value: object) -> int:
    if type(value) not in (str, int):
        raise ValueError("Проверьте выбранные каналы")
    raw = str(value)
    if not 0 < len(raw) <= 10 or not raw.isascii() or not raw.isdigit():
        raise ValueError("Проверьте выбранные каналы")
    number = int(raw)
    if not 0 < number <= 2**31 - 1:
        raise ValueError("Проверьте выбранные каналы")
    return number


def resolve_assignments(body: dict) -> tuple[str, str, list[Assignment]]:
    """Parse trusted preset IDs or exact row indices in the existing CSV format."""
    if not isinstance(body, dict):
        raise ValueError("Проверьте данные плана")
    if body.get("asset_type", "channel") != "channel" or any(body.get(name) for name in (
        "ecosystem_id", "virtual_admin", "first_post", "pin_first_post", "seed_count", "engage_count",
        "description", "short_description", "avatar_style", "username_pattern", "username_exact",
    )):
        raise ValueError("Здесь можно добавить только свои каналы без изменения их настроек")
    source = body.get("geo_preset") or ""
    custom = body.get("custom_cities") or ""
    if not isinstance(source, str) or not isinstance(custom, str) or bool(source) == bool(custom):
        raise ValueError("Выберите либо каталог городов, либо свой список")
    label = body.get("name_pattern") or "Гео-сеть из своих каналов"
    if not isinstance(label, str) or not label.strip() or len(label.strip()) > 120:
        raise ValueError("Название плана должно содержать от 1 до 120 символов")
    raw = body.get("assignments")
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_ROWS:
        raise ValueError(f"Выберите от 1 до {MAX_ROWS} каналов")
    if source:
        if source not in GEO_PRESETS:
            raise ValueError("Неизвестный каталог городов")
        geo = resolve_selection(source, body.get("preset_cities"), explicit=True)
        by_city = {g.get("city_id"): g for g in geo if g.get("city_id")}
    else:
        if len(custom) > 50000 or len(custom.splitlines()) > MAX_ROWS:
            raise ValueError(f"Укажите не более {MAX_ROWS} строк городов")
        geo = parse_custom_geo_list(custom)
        by_city = dict(enumerate(geo))
    key_field = "city_id" if source else "city_index"
    opposite = "city_index" if source else "city_id"

    assignments = []
    covered = set()
    for row in raw:
        if not isinstance(row, dict) or opposite in row:
            raise ValueError("Проверьте назначение каналов по городам")
        key = row.get(key_field)
        if type(key) is not (str if source else int) or key not in by_city:
            raise ValueError("Канал назначен городу, которого нет в выборе")
        covered.add(key)
        assignments.append(Assignment(by_city[key], _managed_id(row.get("managed_id"))))
    if len({r.managed_id for r in assignments}) != len(assignments):
        raise ValueError("Один канал можно назначить только один раз")
    if len(covered) != len(geo):
        raise ValueError("Назначьте хотя бы один канал каждому выбранному городу")
    return label.strip(), source or "custom", assignments


async def list_existing_channels(pool, owner: int, term: str, limit: int, offset: int) -> dict:
    rows = await pool.fetch(
        f"""SELECT m.id::text AS managed_id,m.channel_id::text AS channel_id,m.title,m.username
              FROM managed_channels m WHERE {_FREE_CHANNEL}
               AND ($2='' OR strpos(lower(COALESCE(m.title,'')),lower($2))>0
                          OR strpos(lower(COALESCE(m.username,'')),lower($2))>0
                          OR m.channel_id::text=$2)
             ORDER BY m.id DESC LIMIT $3 OFFSET $4""",
        owner, term, limit + 1, offset,
    )
    return {"channels": [dict(r) for r in rows[:limit]],
            "page": {"limit": limit, "offset": offset, "has_more": len(rows) > limit}}


_GEO_FIELDS = ("country", "country_code", "region", "city", "city_slug", "language", "timezone")


async def create_existing_plan(pool, owner: int, label: str, source: str,
                               assignments: list[Assignment]) -> tuple[int, bool] | None:
    """Return (id, replay) or None. Recheck inventory inside the write transaction."""
    from database.db import create_global_presence_plan

    rows = sorted(assignments, key=lambda row: row.managed_id)
    ids = [row.managed_id for row in rows]
    identity = json.dumps(
        [label, source, [[row.managed_id, *[row.geo.get(k) for k in _GEO_FIELDS]] for row in rows]],
        ensure_ascii=False, separators=(",", ":"),
    )
    digest = hashlib.sha256(identity.encode()).hexdigest()
    async with pool.acquire() as conn, conn.transaction():
        await lock_geo_inventory(conn, owner)
        prior = await conn.fetchval(
            """SELECT id FROM global_presence_plans WHERE owner_id=$1 AND status='done'
                AND geo_selection->>'channel_source'='existing'
                AND geo_selection->>'existing_digest'=$2 LIMIT 1""",
            owner, digest,
        )
        if prior is not None:
            return int(prior), True
        channels = await lock_free_existing_channels(conn, owner, ids)
        if len(channels) != len(rows):
            return None
        settings = {"channel_source": "existing", "geo_source": source, "count": len(rows),
                    "existing_digest": digest}
        plan_id = await create_global_presence_plan(
            conn, owner, "channel", label, None, settings, {}, status="done", project_name=label,
        )
        await conn.executemany(
            """INSERT INTO global_presence_targets (
                plan_id,country,country_code,region,city,city_slug,language,timezone,
                asset_type,planned_name,planned_username,final_username,result_asset_id,status,retryable,role)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,'channel',$9,$10,$10,$11,'done',FALSE,$12)""",
            [(plan_id, *[row.geo.get(k) or None for k in _GEO_FIELDS],
              channels[row.managed_id]["title"], channels[row.managed_id]["username"],
              channels[row.managed_id]["channel_id"], EXISTING_ROLE) for row in rows],
        )
    return int(plan_id), False


def setup_routes(app: web.Application, pool) -> None:
    from services.mini_app_api import _err, _get_uid, _json_resp, _list_limit, _list_offset

    async def existing_geo_channels(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Не удалось подтвердить владельца", 401)
        query = (request.query.get("q") or "").strip().removeprefix("@")
        if len(query) > 120:
            return _err("Запрос поиска слишком длинный")
        try:
            data = await list_existing_channels(
                pool, uid, query, _list_limit(request, 40, 100), _list_offset(request),
            )
        except Exception:
            log.exception("geo existing channel catalog failed for owner %s", uid)
            return _err("Не удалось загрузить свои каналы", 503)
        return _json_resp(data)

    async def create_geo_from_existing(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Не удалось подтвердить владельца", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Проверьте данные плана")
        try:
            label, source, assignments = await asyncio.to_thread(resolve_assignments, body)
        except ValueError as exc:
            return _err(str(exc) if type(exc) is ValueError else "Проверьте данные плана")
        try:
            saved = await create_existing_plan(pool, uid, label, source, assignments)
        except Exception:
            log.exception("geo existing channel assignment failed for owner %s", uid)
            return _err("Не удалось сохранить сеть. Повторите попытку", 503)
        if saved is None:
            return _err("Выбранный канал уже привязан или недоступен. Обновите список.", 409)
        plan_id, reused = saved
        return _json_resp({"ok": True, "plan_id": plan_id, "targets": len(assignments), "reused": reused})

    app.router.add_get("/api/miniapp/global_presence/existing_channels", existing_geo_channels)
    app.router.add_post("/api/miniapp/global_presence/from_existing", create_geo_from_existing)
