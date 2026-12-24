"""Главный экран продаж в мини-аппе: что ждёт владельца сейчас и как идёт неделя.

ЗАЧЕМ. Владелец открывал «Менеджер продаж» и видел список персон, а за каждой —
ленту из десятков полей. Где новые заказы, кто ждёт живого человека, сколько
продано за неделю и что чинить первым — приходилось искать по разным кнопкам
и командам бота. Здесь всё это одним запросом и без ИИ: счётчики из базы,
шаги роста — правилами директора точки (services/sales_director).
"""
from __future__ import annotations

import logging

from services import sales_director

log = logging.getLogger(__name__)

ACTIVE = ("new", "confirmed", "shipping")
STATUS_LABEL = {"new": "Новый", "confirmed": "Подтверждён", "shipping": "В пути",
                "done": "Выполнен", "cancelled": "Отменён", "handoff": "У оператора"}
RECENT_LIMIT = 6

_NOW_SQL = """
SELECT
  (SELECT count(*) FROM bot_sales_orders WHERE owner_id=$1 AND status='new') AS new,
  (SELECT count(*) FROM bot_sales_orders WHERE owner_id=$1 AND status='confirmed') AS confirmed,
  (SELECT count(*) FROM bot_sales_orders WHERE owner_id=$1 AND status='shipping') AS shipping,
  (SELECT count(*) FROM bot_sales_orders WHERE owner_id=$1 AND status='confirmed'
                       AND updated_at < now() - interval '24 hours') AS stuck,
  (SELECT count(*) FROM bot_sales_dialogs WHERE owner_id=$1 AND handed_off) AS handoffs,
  (SELECT count(*) FROM bot_sales_kb_candidates
    WHERE owner_id=$1 AND status='proposed') AS kb_pending
"""

_REVENUE_SQL = """
SELECT currency, sum(total_cents) AS cents, count(*) AS n FROM bot_sales_orders
 WHERE owner_id=$1 AND status IN ('confirmed','shipping','done')
   AND created_at > now() - interval '7 days'
 GROUP BY currency ORDER BY count(*) DESC
"""

_RECENT_SQL = """
SELECT o.id, o.status, o.total_cents, o.currency, o.created_at, o.contact,
       mb.username AS bot_username
  FROM bot_sales_orders o LEFT JOIN managed_bots mb ON mb.bot_id = o.bot_id
 WHERE o.owner_id=$1 AND o.status = ANY($2::text[])
 ORDER BY CASE o.status WHEN 'new' THEN 0 WHEN 'confirmed' THEN 1 ELSE 2 END,
          o.created_at DESC
 LIMIT $3
"""

_PERSONAS_SQL = """
SELECT p.id, p.name, p.avatar_emoji, p.is_active, p.bot_id, mb.username AS bot_username,
       EXISTS (SELECT 1 FROM sales_shops s WHERE s.persona_id = p.id) AS shop,
       (SELECT count(*) FROM bot_sales_products pr
         WHERE pr.persona_id = p.id AND pr.is_active) AS products
  FROM bot_sales_personas p LEFT JOIN managed_bots mb ON mb.bot_id = p.bot_id
 WHERE p.owner_id=$1 ORDER BY p.is_active DESC, p.id
"""


def alerts(now: dict, *, ai_down: bool, personas: list[dict]) -> list[dict]:
    """Что чинить прямо сейчас, самое срочное первым. ЧИСТАЯ.

    Каждая тревога несёт `go` — куда ведёт кнопка в мини-аппе."""
    out = []
    if ai_down:
        out.append({"key": "ai", "text": "ИИ не отвечает клиентам: бот передаёт диалоги людям",
                    "go": "journal"})
    if now.get("handoffs"):
        out.append({"key": "handoffs",
                    "text": f"Ждут живого человека: {now['handoffs']}",
                    "go": "inbox"})
    if now.get("new"):
        out.append({"key": "new", "text": f"Новых заказов: {now['new']}", "go": "orders:new"})
    if now.get("stuck"):
        out.append({"key": "stuck",
                    "text": f"Заказы без движения больше суток: {now['stuck']}",
                    "go": "orders:confirmed"})
    if now.get("kb_pending"):
        out.append({"key": "kb",
                    "text": f"Вопросов ждут ответа для базы знаний: {now['kb_pending']}",
                    "go": "knowledge"})
    if personas and not any(p.get("is_active") and (p.get("bot_id") or p.get("shop")) for p in personas):
        out.append({"key": "off", "text": "Ни один менеджер не работает: включите его и "
                                          "назначьте боту", "go": "manager"})
    return out


def revenue(rows: list[dict]) -> dict:
    """Выручка недели в основной валюте (по числу заказов). ЧИСТАЯ."""
    if not rows:
        return {"cents": 0, "currency": "", "orders": 0, "other": 0}
    top = rows[0]
    return {"cents": int(top["cents"] or 0), "currency": top["currency"] or "",
            "orders": sum(int(r["n"] or 0) for r in rows),
            "other": len(rows) - 1}


def order_row(r: dict) -> dict:
    """Заказ для списка на главном экране. ЧИСТАЯ."""
    contact = r.get("contact") or {}
    if isinstance(contact, str):
        import json
        try:
            contact = json.loads(contact)
        except ValueError:
            contact = {}
    return {"id": r["id"], "status": r["status"],
            "status_label": STATUS_LABEL.get(r["status"], r["status"]),
            "total_cents": int(r.get("total_cents") or 0), "currency": r.get("currency") or "",
            "name": (contact.get("name") or contact.get("имя") or "")[:40],
            "bot": r.get("bot_username") or "",
            "created_at": r["created_at"].isoformat() if r.get("created_at") else None}


async def home(pool, owner_id: int) -> dict:
    from services import ai_watch
    oid = int(owner_id)
    now = dict(await pool.fetchrow(_NOW_SQL, oid) or {})
    now = {k: int(v or 0) for k, v in now.items()}
    personas = [dict(r) for r in await pool.fetch(_PERSONAS_SQL, oid)]
    rev = revenue([dict(r) for r in await pool.fetch(_REVENUE_SQL, oid)])
    recent = [order_row(dict(r)) for r in await pool.fetch(_RECENT_SQL, oid, list(ACTIVE),
                                                           RECENT_LIMIT)]
    week = {}
    try:
        week = sales_director.derive(dict(await pool.fetchrow(sales_director._SQL, oid, 7) or {}))
    except Exception:
        log.debug("sales_home: недельные цифры не прочитаны owner=%s", oid, exc_info=True)
    demand = []
    try:
        from services import sales_demand
        demand = await sales_demand.top(pool, oid, limit=8)
    except Exception:
        log.debug("sales_home: спрос не прочитан owner=%s", oid, exc_info=True)
    return {"now": now, "personas": personas, "revenue": rev, "recent": recent, "demand": demand,
            "week": week, "steps": sales_director.steps(week) if week else [],
            "alerts": alerts(now, ai_down=ai_watch.is_down(), personas=personas)}
