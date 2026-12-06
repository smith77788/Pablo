"""Reconcile local ecosystem links for confirmed Geo results, not Telegram work."""
from __future__ import annotations

import hashlib
import json

# One view of the completed targets and their current owner/catalog binding.
# Names, stored usernames and account credentials are deliberately not needed.
_SCAN = """
    SELECT t.id,t.asset_type, t.result_asset_id,
           (c.channel_id IS NOT NULL OR b.bot_id IS NOT NULL) AS owned,
           (m.id IS NOT NULL) AS linked
      FROM global_presence_plans p
      JOIN global_presence_targets t ON t.plan_id=p.id AND t.status='done'
      LEFT JOIN managed_channels c ON c.owner_id=p.owner_id AND c.channel_id=t.result_asset_id
          AND c.type=t.asset_type AND t.asset_type IN ('channel','group')
          AND c.tg_blocked_at IS NULL AND c.tg_replaced_by IS NULL
      LEFT JOIN managed_bots b ON b.added_by=p.owner_id AND b.bot_id=t.result_asset_id
          AND t.asset_type='bot' AND b.deleted_at IS NULL
      LEFT JOIN ecosystem_members m ON m.ecosystem_id=$3 AND m.owner_id=p.owner_id
          AND m.object_type=t.asset_type AND m.object_id=t.result_asset_id
     WHERE p.owner_id=$1 AND p.id=$2 ORDER BY t.asset_type,t.result_asset_id,t.id
"""


async def _shared_access(conn, owner_id: int, ecosystem_id: int) -> bool:
    return await conn.fetchval(
        "SELECT EXISTS(SELECT 1 FROM ecosystem_members WHERE ecosystem_id=$1 AND owner_id<>$2)",
        ecosystem_id, owner_id,
    )


async def _scan(conn, owner_id: int, plan_id: int, ecosystem_id: int):
    unavailable, linked, missing, by_target = 0, set(), set(), {}
    for row in await conn.fetch(_SCAN, owner_id, plan_id, ecosystem_id):
        if not row["owned"]:
            unavailable += 1
            by_target[row["id"]] = "unavailable"
            continue
        key = (row["asset_type"], row["result_asset_id"])
        (linked if row["linked"] else missing).add(key)
        by_target[row["id"]] = "linked" if row["linked"] else "missing"
    wanted = sorted(missing)
    # Bind confirmation to the exact objects, not merely to the same count.
    revision = hashlib.sha256(json.dumps(
        [owner_id, plan_id, ecosystem_id, wanted], separators=(",", ":"),
    ).encode()).hexdigest()
    return {"linked": len(linked), "missing": len(wanted), "unavailable": unavailable,
            "revision": revision}, wanted, by_target


async def membership_snapshot(pool, owner_id: int, plan_id: int, ecosystem_id: int):
    summary, _, by_target = await _scan(pool, owner_id, plan_id, ecosystem_id)
    summary["shared"] = await _shared_access(pool, owner_id, ecosystem_id)
    return summary, by_target


class GeoMembershipChanged(RuntimeError):
    """Refresh the visible comparison before adding links."""


async def restore_membership(pool, owner_id: int, plan_id: int, revision: str):
    from database.db import record_manual_action
    from services.geo_destination import geo_destination

    async with pool.acquire() as conn, conn.transaction():
        # Coordinate with change-of-destination and first launch.
        await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1,0))",
                           f"global-presence|{owner_id}|{plan_id}")
        dest = await geo_destination(conn, owner_id, plan_id)
        if dest is None:
            raise LookupError("План не найден")
        ecosystem_id = dest["active_id"]
        # An exclusive row lock also conflicts with the membership FK's
        # key-share lock: a concurrent share either commits before the check
        # below, or is independent of this already confirmed private write.
        if ecosystem_id is None or not await conn.fetchval(
            "SELECT id FROM ecosystems WHERE id=$1 AND owner_id=$2 AND status='active' FOR UPDATE",
            ecosystem_id, owner_id,
        ):
            raise GeoMembershipChanged("Экосистема больше недоступна.")
        if await _shared_access(conn, owner_id, ecosystem_id):
            raise GeoMembershipChanged("Связи общей экосистемы нужно проверить отдельно.")

        summary, wanted, _ = await _scan(conn, owner_id, plan_id, ecosystem_id)
        if not wanted:
            return {**summary, "added": 0}
        if summary["revision"] != revision:
            raise GeoMembershipChanged("Список ресурсов изменился. Обновите карточку и подтвердите снова.")

        # Freeze the completed target references and the relevant own catalog
        # rows until the local links are committed. Never infer by @username.
        await conn.fetch(
            "SELECT id FROM global_presence_targets WHERE plan_id=$1 AND status='done' ORDER BY id FOR SHARE",
            plan_id,
        )
        await conn.fetch(
            """SELECT c.id FROM managed_channels c WHERE c.owner_id=$1
                AND EXISTS (SELECT 1 FROM global_presence_targets t
                            WHERE t.plan_id=$2 AND t.status='done'
                              AND t.asset_type IN ('channel','group') AND t.result_asset_id=c.channel_id)
                ORDER BY c.id FOR SHARE""", owner_id, plan_id,
        )
        await conn.fetch(
            """SELECT b.id FROM managed_bots b WHERE b.added_by=$1
                AND EXISTS (SELECT 1 FROM global_presence_targets t
                            WHERE t.plan_id=$2 AND t.status='done'
                              AND t.asset_type='bot' AND t.result_asset_id=b.bot_id)
                ORDER BY b.id FOR SHARE""", owner_id, plan_id,
        )
        summary, wanted, _ = await _scan(conn, owner_id, plan_id, ecosystem_id)
        if not wanted:
            return {**summary, "added": 0}
        if summary["revision"] != revision:
            raise GeoMembershipChanged("Список ресурсов изменился. Обновите карточку и подтвердите снова.")
        added = await conn.fetchval(
            """WITH saved AS (
                 INSERT INTO ecosystem_members (ecosystem_id,owner_id,object_type,object_id)
                 SELECT $1,$2,x.kind,x.id FROM unnest($3::text[],$4::bigint[]) AS x(kind,id)
                 ON CONFLICT (ecosystem_id,object_type,object_id) DO NOTHING RETURNING id
               ) SELECT count(*) FROM saved""",
            ecosystem_id, owner_id, [kind for kind, _ in wanted], [key for _, key in wanted],
        )
        if added:
            await record_manual_action(
                conn, owner_id, "geo_ecosystem_members_restore",
                target=f"План #{plan_id} · Экосистема #{ecosystem_id} · Связей: {added}", require_audit=True,
            )
        now, _, _ = await _scan(conn, owner_id, plan_id, ecosystem_id)
        return {**now, "added": added}
