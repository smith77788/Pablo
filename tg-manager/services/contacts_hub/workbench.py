"""Owner-scoped follow-up queue and transactional reminder actions."""
from __future__ import annotations

from datetime import datetime, time, timedelta, tzinfo
import uuid

BUCKETS = ("overdue", "today", "upcoming")
PAGE_SIZE = 24
ATTENTION = "attention"


_BUCKET_PREDICATES = {
    "overdue": "c.next_reminder_at < $2",
    "today": "c.next_reminder_at >= $2 AND c.next_reminder_at < $3",
    "upcoming": "c.next_reminder_at >= $3 AND c.next_reminder_at >= $2",
    # First non-empty queue, using the same snapshot as its counters.
    ATTENTION: """CASE (SELECT CASE WHEN overdue>0 THEN 'overdue'
                                    WHEN today>0 THEN 'today' ELSE 'upcoming' END FROM totals)
                    WHEN 'overdue' THEN c.next_reminder_at < $2
                    WHEN 'today' THEN c.next_reminder_at >= $2 AND c.next_reminder_at < $3
                    ELSE c.next_reminder_at >= $3 AND c.next_reminder_at >= $2
                  END""",
}

# Counts and page share the statement snapshot. Count only dates, and allow
# the page to seek directly into the owner/due index for the chosen bucket.
# Both sides reject CRM rows whose underlying contact belongs to another owner.
_QUEUE = """
WITH totals AS (
    SELECT COUNT(*) FILTER (WHERE c.next_reminder_at < $2) AS overdue,
           COUNT(*) FILTER (WHERE c.next_reminder_at >= $2 AND c.next_reminder_at < $3) AS today,
           COUNT(*) FILTER (WHERE c.next_reminder_at >= $3 AND c.next_reminder_at >= $2) AS upcoming
    FROM contact_crm c
    JOIN unified_contacts u ON u.id=c.contact_id AND u.owner_id=c.owner_id
    WHERE c.owner_id=$1 AND c.next_reminder_at IS NOT NULL
), chosen AS (
    SELECT c.contact_id, c.stage, c.next_reminder_at, c.next_reminder_text,
           c.updated_at, u.first_name, u.last_name, u.username
    FROM contact_crm c
    JOIN unified_contacts u ON u.id=c.contact_id AND u.owner_id=c.owner_id
    WHERE c.owner_id=$1 AND c.next_reminder_at IS NOT NULL AND ({predicate})
    ORDER BY c.next_reminder_at, c.contact_id LIMIT $4 OFFSET $5
)
SELECT totals.*, chosen.* FROM totals LEFT JOIN chosen ON TRUE
ORDER BY chosen.next_reminder_at, chosen.contact_id
"""


def local_morning(now: datetime, zone: tzinfo, hour: int) -> datetime:
    tomorrow = now.astimezone(zone).date() + timedelta(days=1)
    return datetime.combine(tomorrow, time(hour), zone)


async def queue(pool, uid: int, zone: tzinfo, now: datetime, bucket: str, offset: int) -> dict:
    boundary = local_morning(now, zone, 0)
    predicate = _BUCKET_PREDICATES[bucket]
    rows = await pool.fetch(
        _QUEUE.format(predicate=predicate),
        uid, now, boundary, PAGE_SIZE, offset,
    )
    counts = {k: int(rows[0][k]) for k in BUCKETS}
    if bucket == ATTENTION:
        bucket = next((key for key in BUCKETS if counts[key]), "upcoming")
    tasks = []
    for r in rows:
        if r["contact_id"] is None:
            continue
        name = " ".join(x for x in (r["first_name"], r["last_name"]) if x).strip()
        tasks.append({
            "contact_id": str(r["contact_id"]),
            "contact_name": name or ("@" + r["username"] if r["username"] else "Без имени"),
            "stage": r["stage"],
            "due": r["next_reminder_at"].isoformat(),
            "version": r["updated_at"].isoformat() if r["updated_at"] else None,
            "note": (r["next_reminder_text"] or "")[:800],
        })
    return {"counts": counts, "tasks": tasks, "bucket": bucket, "offset": offset,
            "has_more": offset + len(tasks) < counts[bucket]}


async def apply_reminder_action(pool, uid: int, contact_id: uuid.UUID, *,
                                due: datetime, version: datetime | None,
                                new_due: datetime | None) -> str:
    """One update + history statement; reject stale rows without touching them."""
    action = "complete" if new_due is None else "snooze"
    description = ("Напоминание выполнено" if new_due is None else "Напоминание перенесено")
    return await pool.fetchval(
        """
        WITH owned AS (
            SELECT id FROM unified_contacts WHERE id=$2 AND owner_id=$1
        ), changed AS (
            UPDATE contact_crm c
            SET next_reminder_at=$5,
                next_reminder_text=CASE WHEN $5::timestamptz IS NULL THEN NULL
                                        ELSE c.next_reminder_text END,
                updated_at=GREATEST(clock_timestamp(), c.updated_at+interval '1 microsecond')
            FROM owned
            WHERE c.owner_id=$1 AND c.contact_id=owned.id
              AND c.next_reminder_at=$3 AND c.updated_at IS NOT DISTINCT FROM $4::timestamptz
            RETURNING c.contact_id, c.owner_id
        ), logged AS (
            INSERT INTO contact_crm_activity(owner_id, contact_id, activity_type, description, metadata)
            SELECT owner_id, contact_id, 'task', $6,
                   jsonb_build_object('reminder_action',$7::text,'previous_due',$3::timestamptz,'next_due',$5::timestamptz)
            FROM changed RETURNING id
        )
        SELECT CASE WHEN EXISTS(SELECT 1 FROM logged) THEN 'ok'
                    WHEN EXISTS(SELECT 1 FROM owned) THEN 'stale' ELSE 'missing' END
        """,
        uid, contact_id, due, version, new_due, description, action,
    )
