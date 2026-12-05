"""Read-only rollout planning from the owner's recorded channel inventory."""
from __future__ import annotations

MAX_IDS = 50
MAX_DESCRIPTION_LENGTH = 255
_CHANNEL_TYPES = frozenset(("channel", "broadcast"))
_GROUP_TYPES = frozenset(("group", "supergroup", "chat"))
_STATUS = ("candidate", "manual_check", "unavailable")
_SELECT = """
SELECT c.channel_id, c.title, c.type, c.about, c.is_creator, c.is_admin,
       a.id AS linked_account_id, a.is_active AS linked_account_active
FROM managed_channels c
LEFT JOIN tg_accounts a ON a.id=c.acc_id AND a.owner_id=c.owner_id
WHERE c.owner_id=$1 AND c.channel_id=ANY($2::bigint[])
"""


def _validated_ids(ids: list[int]) -> list[int]:
    if not isinstance(ids, list) or not 1 <= len(ids) <= MAX_IDS:
        raise ValueError(f"Select between 1 and {MAX_IDS} channel IDs")
    if any(type(value) is not int or not -(2**63) <= value < 2**63 for value in ids):
        raise ValueError("Invalid channel ID")
    return list(dict.fromkeys(ids))


def _validate_target(target: str) -> None:
    if not isinstance(target, str) or len(target) > MAX_DESCRIPTION_LENGTH or "\x00" in target:
        raise ValueError(f"Description must be at most {MAX_DESCRIPTION_LENGTH} characters")
    try:
        target.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("Invalid description text") from exc


def _classification(row) -> tuple[str, str]:
    if row is None:
        return "unavailable", "not_in_owned_inventory"
    if row["type"] in _GROUP_TYPES:
        return "unavailable", "not_a_channel"
    if row["type"] not in _CHANNEL_TYPES:
        return "manual_check", "channel_type_unknown"
    if row["linked_account_id"] is None:
        return "unavailable", "account_not_linked"
    if row["linked_account_active"] is not True:
        return "manual_check", "account_state_unknown" if row["linked_account_active"] is None else "account_inactive"
    # Match registry semantics: creator=true/admin=false is contradictory.
    if row["is_creator"] is True and row["is_admin"] is not False:
        return "candidate", "recorded_owner_on_active_account"
    return "manual_check", "recorded_owner_unconfirmed"


async def preview(pool, owner_id: int, ids: list[int], target: str) -> dict:
    """Return local candidates, never a confirmation of remote rights or edits."""
    selected = _validated_ids(ids)
    _validate_target(target)
    rows = await pool.fetch(_SELECT, owner_id, selected)
    by_id = {row["channel_id"]: row for row in rows}
    items = []
    totals = {"requested": len(selected), **dict.fromkeys(_STATUS, 0)}
    canary_rank = {"different": 0, "unknown": 1}
    canary_id = None
    rank = len(canary_rank)
    for channel_id in selected:
        row = by_id.get(channel_id)
        status, reason = _classification(row)
        about = row["about"] if row else None
        comparison = "unknown" if about is None else ("same" if about == target else "different")
        item = {
            "id": str(channel_id),
            "title": row["title"] if row else None,
            "snapshot_about": about,
            "snapshot_comparison": comparison,
            "status": status,
            "reason": reason,
            "telegram_rights": "unverified",
        }
        priority = canary_rank.get(comparison, len(canary_rank))
        if status == "candidate" and priority < rank:
            canary_id = item["id"]
            rank = priority
        totals[status] += 1
        items.append(item)
    return {"items": items, "totals": totals, "canary_id": canary_id,
            "telegram_verified": False, "applied": False}
