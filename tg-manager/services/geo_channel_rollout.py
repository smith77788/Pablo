"""Create one reviewed Geo channel rollout as bounded, separately launchable plans."""
from __future__ import annotations

import hashlib
import json

MAX_ROLLOUT_TARGETS = 20_000
WAVE_SIZE = 50


async def list_waves(conn, owner_id: int, key: str):
    from services.op_status import IN_FLIGHT
    from services.operation_bus import _PRESENCE_CREATION_TYPES

    rows = await conn.fetch(
        """WITH waves AS (
               SELECT id::text AS id,status,
                      (geo_selection->>'rollout_wave')::int AS wave,
                      (geo_selection->>'count')::int AS targets
                 FROM global_presence_plans
                WHERE owner_id=$1 AND asset_type='channel' AND geo_selection->>'rollout_key'=$2
           ), receipts AS (
               SELECT DISTINCT ON (w.id) w.id,q.status
                 FROM waves w JOIN operation_queue q ON q.params->>'plan_id'=w.id
                WHERE q.owner_id=$1 AND q.op_type=ANY($3::text[])
                ORDER BY w.id,(q.status=ANY($4::text[])) DESC,q.id DESC
           )
           SELECT w.id,COALESCE(r.status,w.status) AS status,w.wave,w.targets
             FROM waves w LEFT JOIN receipts r ON r.id=w.id
            ORDER BY w.wave""",
        owner_id, key, list(_PRESENCE_CREATION_TYPES), sorted(IN_FLIGHT),
    )
    return [dict(row) for row in rows]


async def save_rollout(pool, owner_id, name, username, settings, accounts, targets, ecosystem_id):
    from database.db import (
        GlobalPresenceEcosystemUnavailable, create_global_presence_plan, create_global_presence_targets,
    )

    if not 501 <= len(targets) <= MAX_ROLLOUT_TARGETS:
        raise ValueError("Проверьте размер задания на создание каналов")
    parts = [targets[i:i + WAVE_SIZE] for i in range(0, len(targets), WAVE_SIZE)]
    identity = json.dumps([owner_id, ecosystem_id, name, username, settings, accounts, targets],
                          sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    key = hashlib.sha256(identity.encode()).hexdigest()
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1,0))", f"geo-rollout:{key}")
        existing = await list_waves(conn, owner_id, key)
        if existing:
            if [(w["wave"], w["targets"]) for w in existing] != [
                (i, len(part)) for i, part in enumerate(parts, 1)
            ]:
                raise ValueError("Часть сохранённого задания недоступна; дубликат не создан")
            return existing
        if ecosystem_id is not None and not await conn.fetchval(
            "SELECT id FROM ecosystems WHERE id=$1 AND owner_id=$2 AND status='active' FOR SHARE",
            ecosystem_id, owner_id,
        ):
            raise GlobalPresenceEcosystemUnavailable("Экосистема не найдена")
        waves = []
        for i, part in enumerate(parts, 1):
            alternatives = settings.get("username_alternatives")
            spec = {**settings, "count": len(part), "rollout_key": key, "rollout_wave": i}
            if alternatives is not None:
                spec["username_alternatives"] = {t["planned_username"]: alternatives[t["planned_username"]]
                    for t in part if t["planned_username"] in alternatives}
            plan = await create_global_presence_plan(
                conn, owner_id, "channel", name, username, spec, accounts,
                status="pending", ecosystem_id=ecosystem_id,
            )
            await create_global_presence_targets(conn, plan, part)
            if ecosystem_id is not None:
                await conn.execute(
                    "INSERT INTO ecosystem_global_presence(ecosystem_id,plan_id) VALUES($1,$2)", ecosystem_id, plan)
            waves.append({"id": str(plan), "wave": i, "targets": len(part), "status": "pending"})
        return waves

async def guard_wave_launch(conn, owner_id, plan_id, series_step=None):
    from services.geo_destination import GeoDestinationBusy
    from services.op_status import IN_FLIGHT

    key = await conn.fetchval(
        "SELECT geo_selection->>'rollout_key' FROM global_presence_plans WHERE id=$1 AND owner_id=$2",
        int(plan_id), owner_id,
    )
    if not key:
        if series_step is not None:
            raise GeoDestinationBusy("Подтверждённое задание не найдено.")
        return None
    await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1,0))", f"geo-rollout-run:{key}")
    if await conn.fetchval(
        """SELECT EXISTS (
              SELECT 1 FROM global_presence_plans p
                JOIN operation_queue q ON q.owner_id=p.owner_id AND q.params->>'plan_id'=p.id::text
               WHERE p.owner_id=$1 AND p.id<>$2 AND p.geo_selection->>'rollout_key'=$3
                 AND q.op_type='global_presence_channel' AND q.status=ANY($4::text[])
           )""", owner_id, int(plan_id), key, sorted(IN_FLIGHT),
    ):
        raise GeoDestinationBusy("Другая партия этого задания уже в очереди. Дождитесь её завершения.")
    from services.geo_channel_series import admit

    wave = await admit(conn, owner_id, key, plan_id, series_step)
    return key if wave else None
