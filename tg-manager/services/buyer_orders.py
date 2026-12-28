"""Все заказы покупателя в одном кармане: заказы у любых продавцов сети Infragram.

ЗАЧЕМ. Покупатель в мессенджере держит заказы в разных чатах и не знает, где
что: больше 80% ждут, что о задержке им скажут сразу, больше половины получают
обрывочные новости (Sendcloud, 2025). Здесь в главном боте Infragram он видит
все свои заказы у всех продавцов сети: что, у кого, на каком этапе и сколько
этап длится. Каждый заказ у любого продавца сети приводит покупателя в Infragram.

Покупатель видит только свои заказы (customer_chat_id = его Telegram id).
"""
from __future__ import annotations

import html
from datetime import datetime, timezone

LIMIT = 10
SLOW_HOURS = {"confirmed": 48, "shipping": 120}   # дольше — этап затянулся


def _label(status: str) -> str:
    from services.sales_orders import STATUS_LABEL
    return STATUS_LABEL.get(status, status)


def render(rows: list[dict], now: datetime | None = None) -> str:
    """Список заказов (HTML). ЧИСТАЯ."""
    from services.bot_sales_persona import format_price
    if not rows:
        return ("📦 <b>Мои заказы</b>\n\nЗаказов у продавцов Infragram пока нет. "
                "Когда закажете у магазина, который работает через Infragram, заказ "
                "появится здесь со статусом.")
    now = now or datetime.now(timezone.utc)
    lines = ["📦 <b>Мои заказы</b>", ""]
    for r in rows:
        items = r.get("items") or []
        what = ", ".join(str(i.get("name") or "") for i in items if isinstance(i, dict))[:60]
        price = format_price(int(r.get("total_cents") or 0), r.get("currency") or "USD")
        shop = html.escape(str(r.get("shop") or "магазин")[:30])
        line = (f"• №{r['id']} {shop}: {html.escape(what or 'заказ')}, {price} — "
                f"<b>{_label(r['status'])}</b>")
        since = r.get("updated_at") or r.get("created_at")
        limit = SLOW_HOURS.get(r["status"])
        if since and limit:
            hours = int((now - since).total_seconds() // 3600)
            if hours >= limit:
                line += f"\n  ⏳ На этом этапе уже {hours // 24} дн. Можно спросить продавца."
        lines.append(line)
    lines += ["", "Статусы обновляют продавцы. Если заказ задерживается, напишите "
                  "продавцу в том же чате, где заказывали."]
    return "\n".join(lines)


async def list_for(pool, buyer_id: int, limit: int = LIMIT) -> list[dict]:
    rows = await pool.fetch(
        "SELECT o.id, o.status, o.items, o.total_cents, o.currency, o.created_at, "
        "o.updated_at, COALESCE(NULLIF(p.name, ''), mb.first_name, mb.username, "
        "  NULLIF(a.first_name, ''), 'магазин') AS shop "
        "FROM bot_sales_orders o "
        "LEFT JOIN bot_sales_personas p ON p.id = o.persona_id "
        "LEFT JOIN managed_bots mb ON mb.bot_id = o.bot_id AND o.bot_id > 0 "
        "LEFT JOIN tg_accounts a ON o.bot_id < 0 AND a.id = -o.bot_id "
        "WHERE o.customer_chat_id=$1 AND o.status <> 'new' "
        "ORDER BY o.created_at DESC LIMIT $2", int(buyer_id), int(limit))
    out = []
    for r in rows:
        d = dict(r)
        if isinstance(d.get("items"), str):
            import json
            try:
                d["items"] = json.loads(d["items"] or "[]")
            except ValueError:
                d["items"] = []
        out.append(d)
    return out
