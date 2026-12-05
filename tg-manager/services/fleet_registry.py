"""Read-only, owner-scoped inventory. Local registration is not Telegram access."""
from __future__ import annotations

import json
import re

KINDS = frozenset(("all", "account", "channel", "group", "bot", "unknown"))
ROLES = frozenset(("all", "owner", "admin", "member", "unknown"))
PAGE_SIZE = 50

_REGISTRY_TEMPLATE = """
WITH accounts AS {account_materialization}(
    SELECT {account_id} AS id, first_name AS title, username, is_active
    FROM tg_accounts WHERE owner_id=$1
), inventory AS (
    SELECT 'account'::text AS kind, id, title, username,
           CASE WHEN is_active IS FALSE THEN 'disabled'
                WHEN is_active IS TRUE THEN 'registered' ELSE 'unknown' END AS state,
           NULL::text AS account_id, NULL::text AS account_title, NULL::text AS recorded_role
    FROM accounts {account_predicate}
    UNION ALL
    SELECT CASE WHEN c.type IN ('group','supergroup','chat') THEN 'group'
                WHEN c.type IN ('channel','broadcast') THEN 'channel'
                ELSE 'unknown' END AS kind,
           c.channel_id, c.title, c.username,
           CASE WHEN a.id IS NULL THEN 'missing_account'
                WHEN a.is_active IS FALSE THEN 'disabled_account'
                WHEN a.is_active IS NULL THEN 'unknown_account'
                WHEN c.type IS NULL OR c.type NOT IN
                     ('group','supergroup','chat','channel','broadcast') THEN 'unknown'
                ELSE 'registered' END AS state,
           a.id::text, COALESCE(NULLIF(a.title,''), NULLIF(a.username,'')),
           CASE WHEN a.id IS NULL THEN 'unknown'
                WHEN c.is_creator IS TRUE AND c.is_admin IS FALSE THEN 'unknown'
                WHEN c.is_creator IS TRUE THEN 'owner'
                WHEN c.is_admin IS TRUE THEN 'admin'
                WHEN c.is_admin IS FALSE THEN 'member'
                ELSE 'unknown' END
    FROM managed_channels c LEFT JOIN accounts a ON a.id=c.acc_id
    WHERE c.owner_id=$1 {channel_predicate}
    UNION ALL
    SELECT 'bot', bot_id, first_name, username,
           CASE WHEN is_active IS FALSE THEN 'disabled'
                WHEN is_active IS TRUE THEN 'registered' ELSE 'unknown' END,
           NULL::text, NULL::text, NULL::text
    FROM managed_bots WHERE added_by=$1 AND deleted_at IS NULL {bot_predicate}
), matching AS MATERIALIZED (
    SELECT * FROM inventory
    WHERE CASE WHEN lower($2) ~ '^(account|channel|group|bot|unknown):-?[0-9]+$'
               THEN kind||':'||id::text=lower($2)
               ELSE $2='' OR strpos(lower(COALESCE(title,'')), lower($2)) > 0
                          OR strpos(lower(COALESCE(username,'')), lower($2)) > 0
                          OR id::text=$2 END
), filtered AS MATERIALIZED (
    SELECT * FROM matching WHERE ($3='all' OR kind=$3)
          AND (NOT $4 OR state<>'registered')
          AND ($7='all' OR recorded_role=$7)
), page AS (
    SELECT kind, id::text AS id, COALESCE(NULLIF(title,''), NULLIF(username,'')) AS title,
           username, state, account_id, account_title, recorded_role, (state='registered') AS normal_order,
           id AS numeric_order
    FROM filtered ORDER BY normal_order, kind, numeric_order LIMIT $5 OFFSET $6
)
SELECT (SELECT count(*) FROM filtered) AS total,
       (SELECT json_build_object(
            'all', count(*), 'account', count(*) FILTER (WHERE kind='account'),
            'channel', count(*) FILTER (WHERE kind='channel'),
            'group', count(*) FILTER (WHERE kind='group'),
            'bot', count(*) FILTER (WHERE kind='bot'),
            'unknown', count(*) FILTER (WHERE kind='unknown'),
            'attention', count(*) FILTER (WHERE state<>'registered'))
        FROM matching)::text AS counts,
       (SELECT json_build_object(
            'unknown_role', count(*) FILTER (WHERE recorded_role='unknown'),
            'broken_link', count(*) FILTER
                (WHERE state IN ('missing_account','disabled_account','unknown_account')))
        FROM filtered)::text AS coverage,
       (SELECT COALESCE(json_agg(
            json_build_object('kind', p.kind, 'id', p.id, 'title', p.title,
                              'username', p.username, 'state', p.state,
                              'account_id', p.account_id, 'account_title', p.account_title,
                              'recorded_role', p.recorded_role,
                              'ecosystems', links.ecosystems)
            ORDER BY p.normal_order, p.kind, p.numeric_order), '[]'::json)
        FROM page p
        LEFT JOIN LATERAL (
            SELECT COALESCE(json_agg(json_build_object('id', eco.id::text, 'name', eco.name)
                                     ORDER BY eco.id), '[]'::json) AS ecosystems
            FROM (
                SELECT e.id, e.name FROM ecosystem_members m
                JOIN ecosystems e ON e.id=m.ecosystem_id AND e.owner_id=$1
                WHERE m.owner_id=$1 AND m.object_type=p.kind AND m.object_id=p.numeric_order
                ORDER BY e.id LIMIT 3
            ) eco
        ) links ON TRUE)::text AS items
"""


_REGISTRY = _REGISTRY_TEMPLATE.format(
    account_materialization="", account_id="id::bigint", account_predicate="",
    channel_predicate="", bot_predicate="",
)
# Narrow typed deep links before building the inventory, using the existing account/bot
# ID indexes and channel (owner_id, channel_id) unique index. The shared matching
# and projection still compute identical kinds, counts, coverage and page links.
_TYPED_REGISTRY = _REGISTRY_TEMPLATE.format(
    account_materialization="NOT MATERIALIZED ", account_id="id",
    account_predicate="WHERE split_part(lower($2), ':', 1)='account' AND id=$8::bigint",
    channel_predicate="""AND split_part(lower($2), ':', 1) IN ('channel','group','unknown')
                         AND c.channel_id=$8::bigint""",
    bot_predicate="AND split_part(lower($2), ':', 1)='bot' AND bot_id=$8::bigint",
)
_TYPED_QUERY = re.compile(r"(account|channel|group|bot|unknown):(-?[0-9]{1,19})", re.ASCII | re.IGNORECASE)


def _typed_id(query: str) -> int | None:
    match = _TYPED_QUERY.fullmatch(query)
    if not match:
        return None
    raw_id = match[2]
    resource_id = int(raw_id)
    if str(resource_id) != raw_id or not -(2**63) <= resource_id < 2**63:
        return None
    return resource_id


async def read_registry(pool, owner_id: int, query: str, kind: str,
                        attention: bool, offset: int, role: str = "all") -> dict:
    args = (owner_id, query, kind, attention, PAGE_SIZE, offset, role)
    resource_id = _typed_id(query)
    if resource_id is None:
        row = await pool.fetchrow(_REGISTRY, *args)
    else:
        row = await pool.fetchrow(_TYPED_REGISTRY, *args, resource_id)
    items = json.loads(row["items"])
    return {"items": items, "counts": json.loads(row["counts"]),
            "coverage": json.loads(row["coverage"]), "total": row["total"],
            "offset": offset, "has_more": bool(items) and offset + len(items) < row["total"]}
