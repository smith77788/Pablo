"""Убыточные клиенты: во что обходится клиент и что он приносит.

Расход — время команды: ответы клиенту человеком за 90 дней (релей бота и
Хранилище, direction='out') × минут на ответ × цена минуты из настроек CRM.
Бот-продавец сюда не входит: его время ничего не стоит команде. Доход —
сумма сделки: у выигранной — принёс, у открытой — сколько может принести,
у проигранной — ноль.

Считается, только если владелец задал цену минуты (services/crm_settings):
без неё оценка была бы выдумкой. Разные валюты не сравниваются. В карточке
строка появляется, только когда клиент в минусе.
"""
from __future__ import annotations

from typing import Optional

DAYS = 90
NO_DEAL_MIN_REPLIES = 10   # без сделки «в минусе» — только при заметном времени


def compute(replies: int, settings: dict, deal: Optional[dict], owner_currency: str) -> Optional[dict]:
    """None — считать нечем. ЧИСТАЯ."""
    price = settings.get("minute_cost")
    if price is None or not replies:
        return None
    cur = (settings.get("minute_cost_currency") or owner_currency or "").upper()
    cost = round(replies * float(settings.get("minutes_per_reply") or 2) * float(price), 2)
    stage = (deal or {}).get("stage")
    value = float((deal or {}).get("deal_value") or 0)
    deal_cur = ((deal or {}).get("currency") or cur).upper()
    if stage and value and deal_cur != cur:
        return {"replies": replies, "cost": cost, "currency": cur, "comparable": False,
                "losing": False, "days": DAYS}
    revenue = 0.0 if stage == "lost" else value
    if not stage:
        losing = replies >= NO_DEAL_MIN_REPLIES
    else:
        losing = cost > revenue
    return {"replies": replies, "cost": cost, "revenue": round(revenue, 2), "currency": cur,
            "stage": stage, "comparable": True, "losing": losing, "days": DAYS}


_REPLIES_SQL = f"""
SELECT (SELECT COUNT(*) FROM relay_messages m
          JOIN relay_sessions s ON s.id = m.session_id
          JOIN managed_bots b ON b.bot_id = s.bot_id
         WHERE b.added_by = $1 AND s.user_id = $2 AND m.direction = 'out'
           AND m.created_at > NOW() - INTERVAL '{DAYS} days')
     + (SELECT COUNT(*) FROM vault_messages v
         WHERE v.owner_id = $1 AND v.chat_id = $2 AND v.direction = 'out' AND NOT v.is_deleted
           AND COALESCE(v.msg_date, v.created_at) > NOW() - INTERVAL '{DAYS} days')
"""


async def economics(pool, owner_id: int, contact_id: str) -> Optional[dict]:
    from services import crm_settings
    from services.contacts_hub.crm_engine import _owner_currency

    settings = await crm_settings.get(pool, owner_id)
    if settings.get("minute_cost") is None:
        return None
    row = await pool.fetchrow(
        "SELECT uc.telegram_user_id, cc.stage, cc.deal_value, cc.currency "
        "FROM unified_contacts uc LEFT JOIN contact_crm cc "
        "ON cc.contact_id = uc.id AND cc.owner_id = uc.owner_id "
        "WHERE uc.id = $2::uuid AND uc.owner_id = $1", int(owner_id), str(contact_id))
    if not row or not row["telegram_user_id"]:
        return None
    replies = int(await pool.fetchval(_REPLIES_SQL, int(owner_id), int(row["telegram_user_id"])) or 0)
    return compute(replies, settings, dict(row), await _owner_currency(pool, owner_id))
