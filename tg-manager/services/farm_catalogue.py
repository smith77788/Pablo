"""Owner-selected read-only references, not Telegram registrations."""
from __future__ import annotations

import re

_ID = re.compile(r"[1-9][0-9]{0,18}")
MAX_SELECTION = 50
PAGE = 100
_IN_CUSTODY = """r.kind IN ('channel','group') AND r.status IN ('warming','ready')
    AND r.tg_id > 0 AND r.order_id IS NULL AND r.transferred_at IS NULL
    AND NOT r.creator_left
    AND EXISTS (SELECT 1 FROM tg_accounts a
        WHERE a.id=r.creator_acc_id AND a.owner_id=r.owner_id
        AND a.is_active IS TRUE AND NULLIF(a.session_str,'') IS NOT NULL)"""
_NOT_MANAGED = """NOT EXISTS (SELECT 1 FROM managed_channels c
    WHERE c.owner_id=r.owner_id AND c.channel_id=r.tg_id)"""


def parse_selection(ids) -> list[int] | None:
    if (type(ids) is not list or not 1 <= len(ids) <= MAX_SELECTION
            or any(type(v) is not str or not _ID.fullmatch(v) for v in ids)):
        return None
    values = [int(v) for v in ids]
    return values if len(set(values)) == len(values) and max(values) < 2**63 else None


async def list_bookmarks(pool, owner_id: int, *, kind: str = "", search: str = "") -> dict:
    rows = await pool.fetch(
        f"""SELECT r.id, r.kind, r.title, r.username, r.status
            FROM farm_catalogue_bookmarks b JOIN farm_resources r
              ON r.id=b.resource_id AND r.owner_id=b.owner_id
            WHERE b.owner_id=$1 AND {_IN_CUSTODY} AND {_NOT_MANAGED}
              AND ($2::text='' OR r.kind=$2)
              AND ($3::text='' OR strpos(lower(r.title),lower($3))>0
                   OR strpos(lower(COALESCE(r.username,'')),lower($3))>0)
            ORDER BY b.pinned_at DESC, r.id DESC LIMIT {PAGE+1}""",
        owner_id, kind if kind in ("channel", "group") else "", search.strip().lstrip("@")[:64],
    )
    return {"items": [{**dict(r), "id": str(r["id"])} for r in rows[:PAGE]], "more": len(rows) > PAGE}


async def set_bookmarks(pool, owner_id: int, ids: list[int], *, pinned: bool) -> int | None:
    async with pool.acquire() as conn, conn.transaction():
        if not pinned:
            rows = await conn.fetch(
                "DELETE FROM farm_catalogue_bookmarks WHERE owner_id=$1 AND resource_id=ANY($2::bigint[]) "
                "RETURNING resource_id", owner_id, ids)
            return len(rows)
        rows = await conn.fetch(
            f"""SELECT r.id FROM farm_resources r
                  WHERE r.owner_id=$1 AND r.id=ANY($2::bigint[])
                    AND {_IN_CUSTODY} AND {_NOT_MANAGED}
                  ORDER BY r.id FOR UPDATE OF r""", owner_id, ids)
        if len(rows) != len(ids):
            return None
        rows = await conn.fetch(
            """INSERT INTO farm_catalogue_bookmarks(owner_id,resource_id)
               SELECT $1, x FROM unnest($2::bigint[]) AS x
               ON CONFLICT (owner_id,resource_id) DO NOTHING RETURNING resource_id""", owner_id, ids)
        return len(rows)
