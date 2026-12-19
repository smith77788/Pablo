"""Почему проигрываем: факты переписки по сделкам, проигранным за неделю.

ЗАЧЕМ. Причина проигрыша в CRM — то, что написал менеджер («дорого»,
«передумал»). Но часто сделку теряют раньше: клиент ждал ответа дольше
срока или ему неделю никто не писал. Здесь по каждой сделке, проигранной
за 7 дней, переписка проверяется на эти два факта, и в недельной сводке
появляется строка «Почему проигрываем».

ПРАВИЛА.
* Только переписка самого бизнеса (бот, релей, Хранилище), за 30 дней до
  проигрыша. Срок ответа — из настроек CRM.
* «Долго ждали ответа» — хоть одно сообщение клиента ждало нашего ответа
  дольше срока (или так и осталось без ответа).
* «Не напомнили о себе» — последние 7 дней до проигрыша мы клиенту не писали.
* Без ИИ. Клиентам ничего не уходит.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

log = logging.getLogger(__name__)

LOOKBACK = timedelta(days=30)
QUIET = timedelta(days=7)
MAX_DEALS = 50
_OWN = ("bot", "relay", "vault")

_LOST_SQL = """
SELECT DISTINCT ON (h.deal_key) h.deal_key AS contact_id, h.changed_at, uc.telegram_user_id
  FROM crm_stage_history h
  JOIN unified_contacts uc ON uc.owner_id = h.owner_id AND uc.id::text = h.deal_key
 WHERE h.owner_id = $1 AND h.deal_kind = 'contact' AND h.to_stage = 'lost'
   AND NOT COALESCE(h.backfilled, FALSE) AND h.changed_at > NOW() - INTERVAL '7 days'
   AND uc.telegram_user_id IS NOT NULL
 ORDER BY h.deal_key, h.changed_at DESC
 LIMIT 50
"""


def _utc(v) -> Optional[datetime]:
    if isinstance(v, str):
        try:
            v = datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(v, datetime):
        return None
    return v if v.tzinfo else v.replace(tzinfo=timezone.utc)


def facts(msgs: list[dict], lost_at: datetime, target_min: int) -> dict:
    """{'slow': bool, 'silent': bool} по переписке до проигрыша. ЧИСТАЯ."""
    lost_at = _utc(lost_at)
    own = sorted(((_utc(m.get("at")), m.get("direction")) for m in msgs
                  if m.get("source") in _OWN and _utc(m.get("at"))),
                 key=lambda x: x[0])
    own = [(at, d) for at, d in own if lost_at - LOOKBACK <= at <= lost_at]
    target = timedelta(minutes=int(target_min))
    slow, waiting_since = False, None
    for at, d in own:
        if d == "in" and waiting_since is None:
            waiting_since = at
        elif d == "out" and waiting_since is not None:
            slow = slow or at - waiting_since > target
            waiting_since = None
    if waiting_since is not None and lost_at - waiting_since > target:
        slow = True
    silent = bool(own) and not any(d == "out" and at > lost_at - QUIET for at, d in own)
    return {"slow": slow, "silent": silent}


def line(total: int, slow: int, silent: int) -> Optional[str]:
    """Строка сводки. ЧИСТАЯ."""
    if not total or not (slow or silent):
        return None
    parts = []
    if slow:
        parts.append(f"долго ждали ответа — {slow} из {total}")
    if silent:
        parts.append(f"неделю им никто не писал — {silent} из {total}")
    return "🔍 Почему проигрываем: " + ", ".join(parts)


async def review(pool, owner_id: int) -> Optional[str]:
    from services import unified_inbox
    from services.crm_settings import get as settings

    rows = await pool.fetch(_LOST_SQL, int(owner_id))
    if not rows:
        return None
    target = int((await settings(pool, owner_id))["reply_target_min"])
    total = slow = silent = 0
    for r in rows[:MAX_DEALS]:
        thread = await unified_inbox.get_thread(pool, owner_id, int(r["telegram_user_id"]), limit=80)
        msgs = thread.get("messages") or []
        if not any(m.get("source") in _OWN for m in msgs):
            continue
        f = facts(msgs, r["changed_at"], target)
        total += 1
        slow += f["slow"]
        silent += f["silent"]
    return line(total, slow, silent)
