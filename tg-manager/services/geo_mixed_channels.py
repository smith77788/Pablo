"""One confirmed Geo draft combining immutable catalog links and explicit new slots."""
from __future__ import annotations

import hashlib
import json

from services.geo_existing_channels import (
    EXISTING_ROLE, _GEO_FIELDS, _managed_id, lock_free_existing_channels, lock_geo_inventory,
)
from services.presence_planner import build_targets
from services.account_status import DEAD_STATUSES



class RosterUnavailable(ValueError):
    """The requested executor list no longer matches the owner inventory."""


async def resolve_geo_accounts(pool, owner, account_ids) -> dict[int, str]:
    rows = await pool.fetch(
        "SELECT a.id, p.geo_country FROM tg_accounts a "
        "LEFT JOIN user_proxies p ON p.id=a.proxy_id AND p.is_active=TRUE "
        "WHERE a.owner_id=$1 AND a.id=ANY($2::bigint[]) "
        "AND a.is_active=TRUE AND a.session_str IS NOT NULL "
        "AND NOT (COALESCE(a.acc_status,'active')=ANY($3::text[]))",
        owner, account_ids, sorted(DEAD_STATUSES),
    )
    accounts = {int(r["id"]): (r.get("geo_country") or "") for r in rows}
    if accounts.keys() != set(account_ids):
        raise RosterUnavailable("Часть выбранных аккаунтов недоступна. Обновите выбор и повторите.")
    return accounts


def resolve_mixed_slots(raw, geo: list[dict], source: str, per_city: int) -> dict[int, int]:
    """Map each selected registry ID to one explicit (city, slot) position."""
    if not isinstance(raw, list) or not 0 < len(raw) < len(geo) * per_city:
        raise ValueError("В смешанном плане нужен хотя бы один свой и один новый канал")
    preset = source != "custom"
    positions = ({g.get("city_id"): n for n, g in enumerate(geo) if g.get("city_id")}
                 if preset else {n: n for n in range(len(geo))})
    city_field = "city_id" if preset else "city_index"
    conflicting_field = "city_index" if preset else "city_id"
    slots: dict[int, int] = {}
    channels: set[int] = set()
    for row in raw:
        if not isinstance(row, dict) or conflicting_field in row:
            raise ValueError("Проверьте назначение каналов по городам")
        city_key = row.get(city_field)
        if type(city_key) is not (str if preset else int) or city_key not in positions:
            raise ValueError("Канал назначен городу, которого нет в выборе")
        slot = row.get("slot")
        if type(slot) is not int or not 0 <= slot < per_city:
            raise ValueError("Номер места не входит в выбранное число каналов на город")
        index = positions[city_key] * per_city + slot
        channel = _managed_id(row.get("managed_id"))
        if index in slots or channel in channels:
            raise ValueError("Канал и место можно выбрать только один раз")
        slots[index] = channel
        channels.add(channel)
    return slots


def _existing_target(geo, channel):
    return {
        **{key: geo.get(key) or None for key in _GEO_FIELDS},
        "asset_type": "channel",
        "planned_name": channel["title"],
        "planned_username": channel["username"],
        "result_asset_id": channel["channel_id"],
        "role": EXISTING_ROLE,
    }


async def create_mixed_plan(
    pool, owner: int, slots: dict[int, int], geo: list[dict], name_pattern: str, username_pattern: str,
    account_ids: list[int], settings: dict, avatar_style: str | None,
    ecosystem_id: int | None = None,
) -> dict | None:
    """Return original receipt on retry, or None if a selected channel is no longer usable."""
    from database.db import create_global_presence_plan, create_global_presence_targets

    per_city = settings["per_city"]
    identity = json.dumps(
        [sorted(slots.items()), [[g.get("city_id"), *[g.get(k) for k in _GEO_FIELDS]] for g in geo],
         name_pattern, username_pattern, account_ids, settings, avatar_style, ecosystem_id],
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    async with pool.acquire() as conn, conn.transaction():
        await lock_geo_inventory(conn, owner)
        if ecosystem_id is not None and not await conn.fetchval(
            "SELECT id FROM ecosystems WHERE owner_id=$1 AND id=$2 AND status='active' FOR SHARE", owner, ecosystem_id,
        ):
            raise LookupError("Экосистема не найдена")

        prior = await conn.fetchrow(
            """SELECT id,status,geo_selection->'preview' AS preview FROM global_presence_plans
                 WHERE owner_id=$1 AND geo_selection->>'channel_source'='mixed'
                   AND geo_selection->>'mixed_digest'=$2 ORDER BY id LIMIT 1""",
            owner, digest,
        )
        counts = {"targets": len(geo) * per_city, "reused_targets": len(slots),
                  "new_targets": len(geo) * per_city - len(slots), "channel_source": "mixed"}
        if prior is not None:
            from services.geo_destination import geo_destination

            current = await geo_destination(conn, owner, prior["id"])
            if current["active_id"] != ecosystem_id or (ecosystem_id is None and current["required"]):
                raise LookupError("Назначение этого плана уже изменилось. Откройте сохранённый план.")
            data = prior["preview"]
            return {**counts, "plan_id": prior["id"], "reused": True, "status": prior["status"],
                    "preview": json.loads(data) if isinstance(data, str) else data}
        account_geo = await resolve_geo_accounts(conn, owner, account_ids)
        available = await lock_free_existing_channels(conn, owner, sorted(slots.values()))
        if len(available) != len(slots):
            return None
        existing = {n: _existing_target(geo[n // per_city], available[mid]) for n, mid in slots.items()}
        alternatives: dict[str, list[str]] = {}
        ordered = settings["seo_permute"] and bool(username_pattern)
        targets = build_targets(
            geo, "channel", name_pattern, username_pattern or None, account_ids,
            account_geo=account_geo, per_city=per_city, description=settings["description"],
            seo_permute=settings["seo_permute"], username_exact=settings.get("username_exact", False),
            username_alternatives=alternatives if ordered else None, avatar_style=avatar_style,
            existing_slots=existing,
        )
        fresh = [row for index, row in enumerate(targets) if index not in existing]
        preview = [{"name": row["planned_name"], "username": row["planned_username"],
                    "source": "existing" if i in existing else "new"}
                   for i, row in enumerate(targets[:5])]
        config = {
            **settings, "channel_source": "mixed", "mixed_digest": digest,
            "count": len(targets), "existing_count": len(existing), "new_count": len(fresh),
            "preview": preview,
            **({"username_ordered": True, "username_alternatives": alternatives} if ordered else {}),
        }
        plan = await create_global_presence_plan(
            conn, owner, "channel", name_pattern, username_pattern, config,
            {"account_ids": account_ids}, status="pending", ecosystem_id=ecosystem_id,
        )
        await create_global_presence_targets(conn, plan, fresh)
        await conn.executemany(
            """INSERT INTO global_presence_targets (
                plan_id,country,country_code,region,city,city_slug,language,timezone,
                asset_type,planned_name,planned_username,final_username,result_asset_id,status,retryable,role)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,'channel',$9,$10,$10,$11,'done',FALSE,$12)""",
            [(plan, *[row[k] for k in _GEO_FIELDS], row["planned_name"], row["planned_username"],
              row["result_asset_id"], EXISTING_ROLE) for row in existing.values()],
        )
        if ecosystem_id is not None:
            # Link the plan, not the reused channels. The normal creation worker
            # enrolls only channels it newly creates into the chosen ecosystem.
            await conn.execute(
                "INSERT INTO ecosystem_global_presence (ecosystem_id,plan_id) VALUES ($1,$2)", ecosystem_id, plan,
            )
        return {**counts, "plan_id": plan, "reused": False, "status": "pending", "preview": preview}
