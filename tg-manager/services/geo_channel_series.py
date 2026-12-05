"""Advance a reviewed private-channel series only after verified local completion."""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import timedelta

from services.geo_destination import GeoDestinationBusy

log = logging.getLogger(__name__)
_WAIT = 60

_PROVEN_TARGET = ("status='done' AND result_asset_id IS NOT NULL AND error_message IS NULL "
                  "AND (NULLIF(avatar_style,'') IS NULL OR avatar_applied)")
_WAVE_OP_SCOPE = ("id=$1 AND owner_id=$2 AND op_type='global_presence_channel' "
                  "AND params->>'plan_id'=$3 AND params->'geo_series_private'='true'::jsonb")


def _decode(raw):
    return json.loads(raw) if isinstance(raw, str) else raw


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str,
                                     separators=(",", ":")).encode()).hexdigest()


async def _family(conn, owner, plan_id):
    return await conn.fetchval(
        "SELECT geo_selection->>'rollout_key' FROM global_presence_plans "
        "WHERE owner_id=$1 AND id=$2 AND asset_type='channel'", owner, plan_id,
    )


async def _lock(conn, family):
    await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended($1,0))", f"geo-rollout-run:{family}")


async def _state(conn, owner, family):
    return await conn.fetchrow(
        "SELECT *,now() AS checked_at FROM geo_channel_series WHERE owner_id=$1 AND family=$2", owner, family,
    )


def _snapshot(row):
    if not row:
        return None
    return {"status": row["status"], "queued_waves": row["cursor"],
            "waves": len(_decode(row["waves"])), "reason": row["reason"],
            "operation_id": str(row["current_op_id"]) if row["current_op_id"] else None}


async def _progress(conn, row):
    """Show evidence and an earliest possible time, never predict Telegram completion."""
    from services.op_status import IN_FLIGHT

    waves = _decode(row["waves"])
    cursor = row["cursor"]
    current = waves[cursor-1] if cursor else None
    data = {"target_total": sum(w["n"] for w in waves), "confirmed": 0, "current_wave": cursor or None,
            "phase": row["status"], "not_before": None}
    if current:
        counts = await conn.fetchrow(
            f"""SELECT count(DISTINCT result_asset_id) FILTER (WHERE {_PROVEN_TARGET}) AS confirmed,
                       count(DISTINCT result_asset_id) FILTER (WHERE plan_id=$3 AND {_PROVEN_TARGET}) AS current
                  FROM global_presence_targets
                 WHERE plan_id=ANY($1::int[]) AND EXISTS (
                    SELECT 1 FROM global_presence_plans p WHERE p.id=plan_id AND p.owner_id=$2
                 )""",
            [w["id"] for w in waves[:cursor]], row["owner_id"], current["id"],
        )
        data["confirmed"] = counts["confirmed"]
        data["current_confirmed"] = counts["current"]
        data["current_total"] = current["n"]
    if row["status"] != "active":
        if row["status"] == "done" and data["confirmed"] != data["target_total"]:
            data["phase"] = "review"
        return data
    if not current:
        data["phase"] = "checking"
        return data
    op = await conn.fetchrow(
        f"SELECT status,finished_at,scheduled_for,pause_requested FROM operation_queue WHERE {_WAVE_OP_SCOPE}",
        row["current_op_id"], row["owner_id"], str(current["id"]),
    )
    if op and op["status"] in IN_FLIGHT:
        data["phase"] = "pause_requested" if op["pause_requested"] and op["status"] != "paused" else op["status"]
        if data["phase"] in ("pending", "scheduled") and op["scheduled_for"] and op["scheduled_for"] > row["checked_at"]:
            data["phase"] = "scheduled"
            data["not_before"] = op["scheduled_for"].isoformat()
    elif not op or op["status"] != "done" or not op["finished_at"] or counts["current"] != current["n"]:
        data["phase"] = "review"
    elif cursor == len(waves):
        data["phase"] = "finishing"
    else:
        eligible = max(op["finished_at"] + timedelta(seconds=_WAIT), row["due_at"])
        data["phase"] = "spacing" if eligible > row["checked_at"] else "checking"
        if data["phase"] == "spacing":
            data["not_before"] = eligible.isoformat()
    return data


_WAVES_SQL = """
SELECT p.id,p.status,p.ecosystem_id,p.username_pattern,p.account_selection,p.geo_selection,
       EXISTS(SELECT 1 FROM operation_queue q WHERE q.owner_id=p.owner_id
              AND q.op_type='global_presence_channel' AND q.params->>'plan_id'=p.id::text) AS launched,
       ARRAY(SELECT e.ecosystem_id FROM ecosystem_global_presence e WHERE e.plan_id=p.id
             ORDER BY e.ecosystem_id) AS ecosystem_links,
       COALESCE(t.targets,'[]'::jsonb) AS targets
  FROM global_presence_plans p
  LEFT JOIN LATERAL (
      SELECT jsonb_agg(to_jsonb(gt)-'created_at' ORDER BY gt.id) AS targets
        FROM global_presence_targets gt WHERE gt.plan_id=p.id
  ) t ON true
 WHERE p.owner_id=$1 AND p.asset_type='channel' AND p.geo_selection->>'rollout_key'=$2
   AND ($3::int IS NULL OR p.id=$3)
 ORDER BY (p.geo_selection->>'rollout_wave')::int
"""


def _wave(row):
    config = _decode(row["geo_selection"])
    roster = _decode(row["targets"])
    links = row["ecosystem_links"]
    dest = row["ecosystem_id"]
    if (row["launched"] or row["status"] != "pending" or row["username_pattern"]
            or any(config.get(k) for k in ("seed_count", "engage_count", "virtual_admin",
                                            "username_ordered", "username_exact", "first_post", "pin_first_post"))
            or not 1 <= len(roster) <= 50 or (links != ([dest] if dest is not None else []))
            or any(t["planned_username"] or t["status"] != "pending" or t["asset_type"] != "channel"
                   or t["result_asset_id"] or t["role"] == "__existing_channel"
                   or not t["selected_account_id"] for t in roster)):
        raise GeoDestinationBusy("Серия доступна только для новых приватных каналов до первого запуска.")
    return {"id": row["id"], "n": len(roster), "dest": dest,
            "hash": _digest([dest, links, _decode(row["account_selection"]), config, roster])}


async def _review(conn, owner, family):
    rows = await conn.fetch(_WAVES_SQL, owner, family, None)
    if len(rows) < 2:
        raise GeoDestinationBusy("Задание не содержит нескольких партий.")
    waves = [_wave(row) for row in rows]
    destinations = {w["dest"] for w in waves}
    if len(destinations) != 1:
        raise GeoDestinationBusy("У партий разные назначения. Проверьте задание.")
    dest = destinations.pop()
    name = None
    if dest is not None:
        name = await conn.fetchval(
            "SELECT name FROM ecosystems WHERE id=$1 AND owner_id=$2 AND status='active'", dest, owner,
        )
        if name is None:
            raise GeoDestinationBusy("Назначение больше недоступно.")
    return waves, {"revision": _digest([owner, family, waves]), "waves": len(waves),
                   "channels": sum(w["n"] for w in waves), "destination": name,
                   "minimum_gap_seconds": (len(waves)-1)*_WAIT}


async def review(pool, owner, plan_id):
    async with pool.acquire() as conn, conn.transaction(isolation="repeatable_read", readonly=True):
        family = await _family(conn, owner, plan_id)
        if not family:
            raise LookupError("Задание не найдено")
        row = await _state(conn, owner, family)
        if row:
            return {"series": _snapshot(row), "progress": await _progress(conn, row)}
        _, preview = await _review(conn, owner, family)
        return {"review": preview}


async def start(pool, owner, plan_id, revision):
    from services.operation_bus import _enforce_immunity, _enforce_min_plan, OP_REGISTRY
    kind = "global_presence_channel"
    # This is only a review check; a real queue submission checks again.
    await _enforce_min_plan(pool, owner, kind, OP_REGISTRY[kind], consume_quota=False)
    await _enforce_immunity(pool, owner, kind)
    async with pool.acquire() as conn, conn.transaction():
        family = await _family(conn, owner, plan_id)
        if not family:
            raise LookupError("Задание не найдено")
        await _lock(conn, family)
        current = await _state(conn, owner, family)
        if current:
            if current["revision"] == revision:
                return {"series": _snapshot(current)}
            raise GeoDestinationBusy("Серия уже подтверждалась. Откройте её статус.")
        waves, preview = await _review(conn, owner, family)
        if revision != preview["revision"]:
            raise GeoDestinationBusy("Состав задания изменился. Проверьте его снова.")
        row = await conn.fetchrow(
            """INSERT INTO geo_channel_series(owner_id,family,anchor_id,revision,waves,status)
               VALUES($1,$2,$3,$4,$5::jsonb,'active') RETURNING *""",
            owner, family, waves[0]["id"], revision, json.dumps(waves),
        )
        return {"series": _snapshot(row)}


async def stop(pool, owner, plan_id):
    async with pool.acquire() as conn, conn.transaction():
        family = await _family(conn, owner, plan_id)
        if not family:
            raise LookupError("Задание не найдено")
        await _lock(conn, family)
        await conn.execute(
            "UPDATE geo_channel_series SET status='stopped',reason=$3 "
            "WHERE owner_id=$1 AND family=$2 AND status='active'", owner, family,
            "Новые партии не запускаются. Уже начатая операция остаётся в журнале.",
        )
        current = _snapshot(await _state(conn, owner, family))
        if not current:
            raise LookupError("Серия не запущена")
        return {"series": current}


async def _decision(conn, row):
    """Caller owns the family lock. Return (state, reason, reviewed_wave, next_check)."""
    waves = _decode(row["waves"])
    cursor = row["cursor"]
    if row["current_op_id"]:
        from services.op_status import IN_FLIGHT

        previous = waves[cursor-1]
        op = await conn.fetchrow(
            f"SELECT status,finished_at FROM operation_queue WHERE {_WAVE_OP_SCOPE}",
            row["current_op_id"], row["owner_id"], str(previous["id"]),
        )
        if op and op["status"] in IN_FLIGHT:
            return "wait", None, None, row["checked_at"] + timedelta(seconds=_WAIT)
        if not op or op["status"] != "done" or not op["finished_at"]:
            return "held", "Последняя партия не завершилась успешно.", None, None
        proven = await conn.fetchval(
            f"""SELECT count(DISTINCT result_asset_id) FROM global_presence_targets t
                 WHERE t.plan_id=$1 AND {_PROVEN_TARGET} AND EXISTS (
                       SELECT 1 FROM global_presence_plans p WHERE p.id=t.plan_id
                         AND p.owner_id=$2 AND p.asset_type='channel')""",
            previous["id"], row["owner_id"],
        )
        if proven != previous["n"]:
            return "held", "Не все результаты последней партии подтверждены.", None, None
        if cursor == len(waves):
            return "done", None, None, None
        earliest = op["finished_at"] + timedelta(seconds=_WAIT)
        if earliest > row["checked_at"]:
            # A completed wave has a known deadline. Do not restart its
            # full cooldown every time the scheduler checks a little early.
            return "wait", None, None, earliest
    expected = waves[cursor]
    found = await conn.fetchrow(_WAVES_SQL, row["owner_id"], row["family"], expected["id"])
    try:
        if not found or _wave(found) != expected:
            return "held", "Настройки следующей партии изменились после подтверждения.", None, None
    except GeoDestinationBusy:
        return "held", "Следующая партия больше не соответствует подтверждённому составу.", None, None
    return "next", None, expected, None


async def admit(conn, owner, family, plan_id, step):
    """Enforce the prior review inside the same transaction as the queue INSERT."""
    row = await _state(conn, owner, family)
    if step is None:
        if row and row["status"] == "active":
            raise GeoDestinationBusy("Этим заданием уже управляет подтверждённая серия.")
        return
    if not row or row["status"] != "active" or step != (row["revision"], row["cursor"]):
        raise GeoDestinationBusy("Подтверждение серии изменилось или серия остановлена.")
    action, _, wave, _ = await _decision(conn, row)
    if action != "next" or wave["id"] != int(plan_id):
        raise GeoDestinationBusy("Партия ещё не готова к постановке в очередь.")
    return wave


async def record_claim(conn, owner, family, op_id):
    await conn.execute(
        "UPDATE geo_channel_series SET cursor=cursor+1,current_op_id=$3,"
        "due_at=now()+make_interval(secs=>$4) WHERE owner_id=$1 AND family=$2",
        owner, family, op_id, float(_WAIT),
    )


async def _prepare(pool, owner, family):
    async with pool.acquire() as conn, conn.transaction():
        await _lock(conn, family)
        row = await _state(conn, owner, family)
        if not row or row["status"] != "active":
            return None
        action, reason, wave, next_check = await _decision(conn, row)
        if action == "next":
            return (row["revision"], row["cursor"]), wave
        if action == "wait":
            await conn.execute(
                "UPDATE geo_channel_series SET due_at=$3 "
                "WHERE owner_id=$1 AND family=$2", owner, family, next_check,
            )
        else:
            await conn.execute(
                "UPDATE geo_channel_series SET status=$3,reason=$4 WHERE owner_id=$1 AND family=$2",
                owner, family, action, reason,
            )
        return None


async def advance_due(pool):
    from bot.utils.subscription import require_plan
    from services import operation_bus
    from services.geo_destination import GeoDestinationUnavailable

    rows = await pool.fetch(
        "SELECT owner_id,family FROM geo_channel_series WHERE status='active' AND due_at<=now() "
        "ORDER BY due_at, owner_id, family LIMIT 8",
    )
    for row in rows:
        owner, family = row["owner_id"], row["family"]
        try:
            proposed = await _prepare(pool, owner, family)
        except Exception:
            log.exception("Geo series review failure owner=%d", owner)
            continue
        if not proposed:
            continue
        step, wave = proposed
        try:
            tier = operation_bus.OP_REGISTRY["global_presence_channel"]["min_plan"]
            if not await require_plan(pool, owner, tier):
                raise PermissionError("Тариф больше не позволяет продолжить серию")
            await operation_bus.submit(
                pool, owner, "global_presence_channel",
                {"plan_id": wave["id"], "asset_type": "channel",
                 "confirmed_destination": str(wave["dest"]) if wave["dest"] is not None else ""},
                total_items=wave["n"], replay_presence_creation=True, geo_series_step=step,
            )
        except GeoDestinationBusy:
            # A second scheduler or user stop won the race; don't overwrite it.
            continue
        except (PermissionError, GeoDestinationUnavailable):
            async with pool.acquire() as conn, conn.transaction():
                await _lock(conn, family)
                await conn.execute(
                    "UPDATE geo_channel_series SET status='held',reason=$5 "
                    "WHERE owner_id=$1 AND family=$2 AND revision=$3 AND cursor=$4 AND status='active'",
                    owner, family, *step, "Запуск приостановлен: проверьте права и назначение.",
                )
        except Exception:
            log.exception("Geo series scheduling failure owner=%d", owner)
