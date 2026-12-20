"""«Сегодня» в CRM мини-аппа: что сделать сейчас, по именам и с карточкой в одно касание.

ЗАЧЕМ. Обещания, договорённости и напоминания лежат в карточках клиентов, и
чтобы узнать, что горит, надо открыть каждую. Здесь — одна короткая лента:
что мы обещали и не успели, что обещали на сегодня, какие договорённости
ждут фиксации или ответа клиента, кто из клиентов не сделал обещанного.
Касание строки открывает карточку клиента. Утренний план в боте
(services/crm_morning_plan) остаётся: он приходит сам, а лента — по запросу.
"""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)

PER_GROUP = 5
GROUPS = (
    ("ours_late", "🔴 Мы обещали, срок прошёл"),
    ("ours_today", "📅 Обещали на сегодня"),
    ("pact_fix", "✋ Похоже, договорились — зафиксируйте"),
    ("pact_wait", "⏳ Ждут подтверждения клиента"),
    ("theirs_late", "💸 Клиент обещал и не сделал"),
)

_NAME = ("COALESCE(NULLIF(TRIM(COALESCE(uc.first_name,'') || ' ' || COALESCE(uc.last_name,'')), ''), "
         "NULLIF(uc.display_name, ''), '@' || NULLIF(uc.username, ''), 'без имени')")

_SQL = f"""
SELECT 'ours_late' AS g, uc.id AS contact_id, {_NAME} AS name, p.text AS what, p.due_at AS at
  FROM crm_promises p JOIN unified_contacts uc ON uc.id = p.contact_id AND uc.owner_id = p.owner_id
 WHERE p.owner_id = $1 AND p.who = 'us' AND p.status = 'open' AND p.due_at < NOW()
UNION ALL
SELECT 'ours_today', uc.id, {_NAME}, p.text, p.due_at
  FROM crm_promises p JOIN unified_contacts uc ON uc.id = p.contact_id AND uc.owner_id = p.owner_id
 WHERE p.owner_id = $1 AND p.who = 'us' AND p.status = 'open' AND p.due_at >= NOW()
   AND (p.due_at AT TIME ZONE $2)::date = (NOW() AT TIME ZONE $2)::date
UNION ALL
SELECT 'theirs_late', uc.id, {_NAME}, p.text, p.due_at
  FROM crm_promises p JOIN unified_contacts uc ON uc.id = p.contact_id AND uc.owner_id = p.owner_id
 WHERE p.owner_id = $1 AND p.who = 'client' AND p.status = 'open' AND p.due_at < NOW()
UNION ALL
SELECT 'pact_fix', uc.id, {_NAME}, d.quote, d.quote_at
  FROM deal_pacts d JOIN unified_contacts uc ON uc.id = d.contact_id AND uc.owner_id = d.owner_id
 WHERE d.owner_id = $1 AND d.status = 'proposed' AND d.created_at > NOW() - INTERVAL '14 days'
UNION ALL
SELECT 'pact_wait', uc.id, {_NAME}, d.quote, d.sent_at
  FROM deal_pacts d JOIN unified_contacts uc ON uc.id = d.contact_id AND uc.owner_id = d.owner_id
 WHERE d.owner_id = $1 AND d.status = 'sent' AND d.sent_at < NOW() - INTERVAL '1 hour'
ORDER BY at NULLS LAST
LIMIT 200
"""


def group(rows: list[dict]) -> list[dict]:
    """Строки → группы в порядке важности, до PER_GROUP в каждой. ЧИСТАЯ."""
    out = []
    for key, label in GROUPS:
        items = [r for r in rows if r.get("g") == key]
        if not items:
            continue
        out.append({"key": key, "label": label, "n": len(items),
                    "items": [{"contact_id": str(r["contact_id"]), "name": str(r["name"]),
                               "what": str(r.get("what") or "")[:90]} for r in items[:PER_GROUP]]})
    return out


async def for_owner(pool, owner_id: int) -> list[dict]:
    from services.crm_promises import owner_tz
    tz = await owner_tz(pool, int(owner_id))
    tz_name = getattr(tz, "key", None) or "UTC"
    rows = await pool.fetch(_SQL, int(owner_id), tz_name)
    return group([dict(r) for r in rows])


async def safe_for_owner(pool, owner_id: int) -> list[dict]:
    try:
        return await for_owner(pool, owner_id)
    except Exception:
        log.warning("crm_today: лента не собралась owner=%s", owner_id, exc_info=True)
        return []
