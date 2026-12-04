"""Review and stage owner-scoped desired descriptions. Never calls Telegram."""
from __future__ import annotations

import json
from uuid import uuid4

from services.channel_description_rollout import preview


class DescriptionPlanMissing(Exception):
    pass


class DescriptionPlanConflict(Exception):
    pass


_TARGETS = """
SELECT c.channel_id, c.acc_id
FROM managed_channels c JOIN tg_accounts a ON a.id=c.acc_id AND a.owner_id=c.owner_id
WHERE c.owner_id=$1 AND c.channel_id=ANY($2::bigint[]) AND a.is_active IS TRUE
  AND c.is_creator IS TRUE AND c.is_admin IS DISTINCT FROM FALSE
  AND c.type IN ('channel','broadcast')
ORDER BY c.channel_id
"""

_STAGE = """
WITH wanted AS (
    SELECT * FROM unnest($2::bigint[], $4::bigint[]) AS w(channel_id,expected)
)
INSERT INTO channel_description_intents(owner_id,channel_id,desired,version)
SELECT $1,w.channel_id,$3,1
FROM wanted w
WHERE w.expected=0 OR EXISTS (
  SELECT 1 FROM channel_description_intents t
  WHERE t.owner_id=$1 AND t.channel_id=w.channel_id AND t.version=w.expected
)
ORDER BY w.channel_id
ON CONFLICT(owner_id,channel_id) DO UPDATE SET
    desired=EXCLUDED.desired, version=channel_description_intents.version+1,
    updated_at=clock_timestamp()
WHERE channel_description_intents.version=(
    SELECT w.expected FROM wanted w WHERE w.channel_id=EXCLUDED.channel_id
)
RETURNING channel_id
"""


def _decoded(value):
    return json.loads(value) if isinstance(value, str) else value


async def new_plan(pool, owner_id: int, ids: list[int], desired: str) -> dict:
    async with pool.acquire() as conn:
        async with conn.transaction(isolation="repeatable_read"):
            result = await preview(conn, owner_id, ids, desired)
            result = {**result, "desired": desired, "mode": "preview", "plan_id": None}
            # Leave read-only classifications useful without ever admitting an
            # unknown/foreign row to the persisted plan.
            candidate_ids = [int(row["id"]) for row in result["items"]
                             if row["status"] == "candidate" and row["snapshot_comparison"] != "same"]
            if not candidate_ids or result["canary_id"] is None:
                return result
            candidates = await conn.fetch(_TARGETS, owner_id, candidate_ids)
            by_id = {row["channel_id"]: row["acc_id"] for row in candidates}
            if set(by_id) != set(candidate_ids):
                raise DescriptionPlanConflict
            versions = await conn.fetch(
                "SELECT channel_id,version,desired FROM channel_description_intents WHERE owner_id=$1 "
                "AND channel_id=ANY($2::bigint[])", owner_id, candidate_ids,
            )
            version_by_id = {row["channel_id"]: row["version"] for row in versions}
            desired_by_id = {str(row["channel_id"]): row["desired"] for row in versions}
            for item in result["items"]:
                if int(item["id"]) in by_id:
                    item["current_desired"] = desired_by_id.get(item["id"])
            frozen = [[cid, by_id[cid], version_by_id.get(cid, 0)] for cid in sorted(candidate_ids)]
            key = uuid4()
            await conn.execute(
                "INSERT INTO channel_description_plans(owner_id,id,desired,targets,canary_id,valid_until) "
                "VALUES($1,$2,$3,$4::jsonb,$5,clock_timestamp()+interval '1 hour')",
                owner_id, key, desired, json.dumps(frozen), int(result["canary_id"]),
            )
            result["plan_id"] = str(key)
            return result


async def save_stage(pool, owner_id: int, plan_id, stage: str) -> dict:
    if stage not in ("canary", "remaining"):
        raise ValueError("stage")
    async with pool.acquire() as conn:
        async with conn.transaction():
            plan = await conn.fetchrow(
                "SELECT desired,targets,canary_id,canary_receipt,remaining_receipt,"
                "valid_until>clock_timestamp() AS active "
                "FROM channel_description_plans WHERE owner_id=$1 AND id=$2 FOR UPDATE",
                owner_id, plan_id,
            )
            if not plan:
                raise DescriptionPlanMissing
            prior = plan["canary_receipt" if stage == "canary" else "remaining_receipt"]
            if prior is not None:
                return {**_decoded(prior), "replayed": True}
            if not plan["active"] or (stage == "remaining" and plan["canary_receipt"] is None):
                raise DescriptionPlanConflict
            all_targets = _decoded(plan["targets"])
            canary = next(x for x in all_targets if x[0] == plan["canary_id"])
            frozen = [x for x in all_targets if (x[0] == canary[0]) == (stage == "canary")]
            ids = [x[0] for x in frozen]
            relevant = all_targets if stage == "remaining" else frozen
            current = await conn.fetch(_TARGETS + " FOR NO KEY UPDATE OF c FOR SHARE OF a",
                                       owner_id, [x[0] for x in relevant])
            if {r["channel_id"]: r["acc_id"] for r in current} != {cid: aid for cid, aid, _ in relevant}:
                raise DescriptionPlanConflict
            if stage == "remaining":
                proposed = await conn.fetchrow(
                    "SELECT version,desired FROM channel_description_intents "
                    "WHERE owner_id=$1 AND channel_id=$2 FOR SHARE", owner_id, canary[0],
                )
                if not proposed or proposed["version"] != canary[2] + 1 or proposed["desired"] != plan["desired"]:
                    raise DescriptionPlanConflict
            if ids:
                changed = await conn.fetch(_STAGE, owner_id, ids, plan["desired"], [x[2] for x in frozen])
                if len(changed) != len(ids):
                    raise DescriptionPlanConflict
            receipt = {"stage": stage, "saved": len(ids), "replayed": False, "telegram_changed": False}
            await conn.execute(
                "UPDATE channel_description_plans SET "
                "canary_receipt=CASE WHEN $4='canary' THEN $3::jsonb ELSE canary_receipt END, "
                "remaining_receipt=CASE WHEN $4='remaining' THEN $3::jsonb ELSE remaining_receipt END "
                "WHERE owner_id=$1 AND id=$2",
                owner_id, plan_id, json.dumps(receipt), stage,
            )
            return receipt
