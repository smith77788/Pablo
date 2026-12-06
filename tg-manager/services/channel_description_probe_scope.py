"""Resolve the local scope of a read-only channel canary probe.

This boundary performs no Telegram requests. Its token field is an internal
credential, not part of the public probe response.
"""
from __future__ import annotations

import re
from uuid import UUID

from services.token_vault import decrypt_token

_SCOPE = """
SELECT c.channel_id, i.desired, i.version, b.bot_id, b.token
FROM channel_description_plans AS p
JOIN channel_description_intents AS i
  ON i.owner_id=p.owner_id AND i.channel_id=p.canary_id AND i.desired=p.desired
JOIN managed_channels AS c ON c.owner_id=p.owner_id AND c.channel_id=p.canary_id
JOIN tg_accounts AS a ON a.id=c.acc_id AND a.owner_id=p.owner_id AND a.is_active IS TRUE
JOIN managed_bots AS b
  ON b.bot_id=$3 AND b.added_by=p.owner_id AND b.is_active IS TRUE AND b.deleted_at IS NULL
WHERE p.owner_id=$1 AND p.id=$2 AND p.valid_until>clock_timestamp()
  AND p.canary_receipt @> '{"stage":"canary","saved":1}'::jsonb
  AND c.is_creator IS TRUE AND c.is_admin IS DISTINCT FROM FALSE
  AND c.type IN ('channel','broadcast')
  AND (
    SELECT count(*)=1 AND bool_and(t.item=jsonb_build_array(c.channel_id,c.acc_id,i.version-1))
    FROM jsonb_array_elements(
      CASE WHEN jsonb_typeof(p.targets)='array' THEN p.targets ELSE '[]'::jsonb END
    ) AS t(item)
    WHERE t.item->0=to_jsonb(p.canary_id)
  )
"""


def _valid_id(value: int) -> bool:
    return type(value) is int and 0 < value < 2**63


async def resolve(pool, owner_id: int, plan_id: UUID, bot_id: int) -> dict | None:
    """Resolve one staged canary with a currently eligible first-party bot."""
    if not (_valid_id(owner_id) and isinstance(plan_id, UUID) and _valid_id(bot_id)):
        return None
    row = await pool.fetchrow(_SCOPE, owner_id, plan_id, bot_id)
    if not row:
        return None
    credential = decrypt_token(row["token"])
    if not credential or credential.startswith("ENC:"):
        return None
    prefix, _, secret = credential.partition(":")
    if prefix != str(bot_id) or not re.fullmatch(r"[A-Za-z0-9_-]+", secret):
        return None
    return {
        "channel_id": row["channel_id"],
        "desired": row["desired"],
        "version": row["version"],
        "bot_id": row["bot_id"],
        "token": credential,
    }
