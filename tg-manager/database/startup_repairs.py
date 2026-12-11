"""Keep idempotent startup column repairs away from hot tables when already applied."""

import re
from collections.abc import Iterable
from logging import Logger


# Scope deliberately mirrors only the unqualified, unquoted ADD COLUMN items
# in main's trusted startup list. Everything else retains its old behavior.
_ADD_IF_MISSING = re.compile(
    r"^ALTER\s+TABLE\s+([a-z_][a-z_0-9]*)\s+ADD\s+COLUMN\s+IF\s+NOT\s+EXISTS\s+"
    r"([a-z_][a-z_0-9]*)(?=\s)", re.IGNORECASE | re.ASCII,
)

_KNOWN_COLUMNS = """
SELECT wanted.rel, wanted.col
  FROM unnest($1::text[], $2::text[]) AS wanted(rel,col)
  JOIN pg_catalog.pg_attribute att
    ON att.attrelid=pg_catalog.to_regclass(wanted.rel)
   AND att.attname=wanted.col AND att.attnum>0 AND NOT att.attisdropped
"""


async def apply_startup_repairs(pool, statements: Iterable[str], logger: Logger) -> None:
    """Skip only proven no-ops; keep ordered execution and fail-soft repair."""
    identified = []
    for ddl in statements:
        # Compound statements or multi-action ALTERs must never be
        # mistaken for a conditional single-column repair.
        simple = ddl.rstrip().removesuffix(";")
        match = _ADD_IF_MISSING.match(simple) if not any(c in simple for c in ";,") else None
        key = tuple(part.lower() for part in match.groups()) if match else None
        identified.append((ddl, key))
    keys = sorted({key for _, key in identified if key})
    existing = set()
    if keys:
        try:
            # PostgreSQL still takes ACCESS EXCLUSIVE for ADD COLUMN IF NOT
            # EXISTS. Read the catalog before touching an already-hot relation.
            rows = await pool.fetch(_KNOWN_COLUMNS, [r for r, _ in keys], [c for _, c in keys], timeout=3)
            existing = {(row["rel"], row["col"]) for row in rows}
        except Exception:
            logger.warning("startup schema catalog unavailable; running legacy repairs")
    skipped = 0
    for ddl, key in identified:
        if key in existing:
            skipped += 1
            continue
        try:
            await pool.execute(ddl)
        except Exception:
            logger.warning("startup self-heal DDL failed: %.90s", ddl)
    if skipped:
        logger.info("startup schema skipped %d already-existing column repairs", skipped)


# Match the exact deparsed validated schema_v189 CHECK on supported PostgreSQL.
# Unknown definitions deliberately take the serialized, atomic repair path.
_SUBSCRIPTION_PLAN_CHECK = (
    "CHECK ((plan = ANY (ARRAY['free'::text, 'paid'::text, 'starter'::text, "
    "'pro'::text, 'enterprise'::text])))"
)
_SUBSCRIPTION_PLAN_IS_CURRENT = """
SELECT EXISTS (
    SELECT 1 FROM pg_catalog.pg_constraint c
     WHERE c.conrelid=pg_catalog.to_regclass('subscriptions')
       AND c.conname='subscriptions_plan_check'
       AND c.contype='c' AND c.convalidated AND NOT c.connoinherit
       AND pg_catalog.pg_get_constraintdef(c.oid, false)=$1
)
"""
_REPLACE_SUBSCRIPTION_PLAN_CHECK = """
ALTER TABLE subscriptions
    DROP CONSTRAINT IF EXISTS subscriptions_plan_check,
    ADD CONSTRAINT subscriptions_plan_check
        CHECK (plan = ANY (ARRAY['free', 'paid', 'starter', 'pro', 'enterprise']))
"""


async def repair_subscription_plan_constraint(pool, logger: Logger) -> None:
    """Normal startup reads metadata only; a legacy repair must be atomic."""
    try:
        async with pool.acquire(timeout=2) as conn:
            if await conn.fetchval(_SUBSCRIPTION_PLAN_IS_CURRENT, _SUBSCRIPTION_PLAN_CHECK, timeout=2):
                return
            async with conn.transaction():
                # Serialize actual repairs, but never queue this lock for
                # already-current schemas in the first place.
                await conn.execute("SET LOCAL lock_timeout = '1200ms'", timeout=2)
                await conn.execute("LOCK TABLE subscriptions IN ACCESS EXCLUSIVE MODE", timeout=2)
                if not await conn.fetchval(_SUBSCRIPTION_PLAN_IS_CURRENT, _SUBSCRIPTION_PLAN_CHECK, timeout=2):
                    await conn.execute(_REPLACE_SUBSCRIPTION_PLAN_CHECK, timeout=6)
    except Exception as exc:
        # Existing invalid or unrecognised source data never gets removed or
        # rewritten, and rollback keeps the prior CHECK if validation fails.
        logger.warning("startup: subscription plan constraint repair deferred (%s)", type(exc).__name__)
