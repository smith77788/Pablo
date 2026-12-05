"""An explicit, owner-scoped destination for Geo resources; no newest-project fallback."""
from __future__ import annotations


async def geo_destination(pool, owner_id: int, plan_id: int):
    """Return the available destination and whether any destination was chosen.

    A legacy link-only plan may have one destination; ambiguity is unavailable.
    The saved ID is never treated as permission to enroll in a different owner's
    ecosystem. Consumers receive only a verified active ID.
    """
    return await pool.fetchrow(
        """SELECT e.id AS active_id,
                  (p.ecosystem_id IS NOT NULL OR l.n > 0) AS required
             FROM global_presence_plans p
             CROSS JOIN LATERAL (
                 SELECT count(*) AS n,min(links.ecosystem_id) AS id
                   FROM ecosystem_global_presence links WHERE links.plan_id=p.id
             ) l
             LEFT JOIN ecosystems e ON e.owner_id=p.owner_id AND e.status='active'
                  AND e.id=CASE
                      WHEN l.n=0 THEN p.ecosystem_id
                      WHEN l.n=1 AND (p.ecosystem_id IS NULL OR p.ecosystem_id=l.id) THEN l.id
                  END
            WHERE p.owner_id=$1 AND p.id=$2""",
        owner_id, plan_id,
    )


class GeoDestinationUnavailable(RuntimeError):
    """A confirmed destination can no longer accept work."""


class GeoDestinationBusy(RuntimeError):
    """A plan for the destination already has work in the queue."""


async def lock_geo_launch_destination(conn, owner_id, plan_id):
    destination = await geo_destination(conn, owner_id, int(plan_id))
    if destination and destination["required"]:
        active = destination["active_id"]
        if active is None or not await conn.fetchval(
            "SELECT id FROM ecosystems WHERE id=$1 AND owner_id=$2 AND status='active' FOR SHARE",
            active, owner_id,
        ):
            raise GeoDestinationUnavailable(
                "Выбранная экосистема недоступна. Сохраните новый план с другим назначением."
            )


async def attach_geo_members(pool, owner_id, ecosystem_id, object_type, object_id, account_id):
    """Recheck the destination under the same lock as these local writes."""
    from services.ecosystem_brain import add_member

    async with pool.acquire() as conn, conn.transaction():
        active = await conn.fetchval(
            "SELECT id FROM ecosystems WHERE id=$1 AND owner_id=$2 AND status='active' FOR SHARE",
            ecosystem_id, owner_id,
        )
        if active is None:
            return False
        result = await add_member(conn, ecosystem_id, owner_id, object_type, object_id)
        if result and account_id:
            await add_member(conn, ecosystem_id, owner_id, "account", account_id)
        return result


async def unlink_deleted_geo_destination(conn, owner_id, ecosystem_id):
    """Remove live links, preserving the failed destination instead of falling back."""
    from services.op_status import IN_FLIGHT
    from services.operation_bus import _PRESENCE_CREATION_TYPES

    if await conn.fetchval(
        """SELECT EXISTS (
               SELECT 1
                 FROM global_presence_plans p
                 JOIN operation_queue q ON q.owner_id=p.owner_id AND q.params->>'plan_id'=p.id::text
                WHERE p.owner_id=$1 AND q.status=ANY($3::text[]) AND q.op_type=ANY($4::text[])
                  AND (p.ecosystem_id=$2 OR EXISTS (
                         SELECT 1 FROM ecosystem_global_presence l WHERE l.ecosystem_id=$2 AND l.plan_id=p.id
                  ))
           )""",
        owner_id, ecosystem_id, sorted(IN_FLIGHT), list(_PRESENCE_CREATION_TYPES),
    ):
        raise GeoDestinationBusy("Гео-сеть ещё выполняется. Дождитесь окончания или остановите запуск.")
    await conn.execute(
        """UPDATE global_presence_plans p SET ecosystem_id=$2
            WHERE p.owner_id=$1 AND p.ecosystem_id IS NULL
              AND EXISTS (SELECT 1 FROM ecosystem_global_presence l
                            WHERE l.ecosystem_id=$2 AND l.plan_id=p.id)""",
        owner_id, ecosystem_id,
    )
    await conn.execute("DELETE FROM ecosystem_global_presence WHERE ecosystem_id=$1", ecosystem_id)
