"""Счёт по заказу за секунду (план CRM, В5, первая версия).

Под уведомлением о заказе кнопка «📄 Счёт»: бот присылает нажавшему файл
Word со счётом — товары, количество, цены, скидка, итог, название компании
и реквизиты оплаты из настроек бота-продавца. Файл открывается на телефоне и
печатается в PDF.

CRM только готовит файл: отправляет его клиенту человек. Ссылки на оплату в
первой версии нет. Права — как у кнопок статуса заказа: владелец или его
команда на этом боте (services/sales_desk.can_act). Без ИИ.
"""
from __future__ import annotations

import io
import json
from typing import Optional

_ORDER_SQL = """
SELECT o.id, o.owner_id, o.bot_id, o.created_at, o.customer_name, o.customer_username,
       o.items, o.contact, o.total_cents, COALESCE(o.discount_cents, 0) AS discount_cents, o.currency,
       COALESCE(p.company_name, '') AS company_name, COALESCE(p.payment_details, '') AS payment_details
  FROM bot_sales_orders o
  LEFT JOIN bot_sales_personas p ON p.id = o.persona_id
 WHERE o.id = $1
"""


def _money(cents: int) -> str:
    return f"{cents / 100:,.2f}".replace(",", " ")


def lines(order: dict) -> list[tuple[str, int, int, int]]:
    """(товар, кол-во, цена, сумма) в копейках. ЧИСТАЯ."""
    items = order.get("items")
    if isinstance(items, str):
        try:
            items = json.loads(items)
        except ValueError:
            items = []
    out = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        qty = max(int(it.get("qty") or 1), 1)
        price = int(it.get("price_cents") or 0)
        out.append((str(it.get("name") or "товар"), qty, price, price * qty))
    return out


def build_docx(order: dict) -> bytes:
    """Файл Word со счётом. ЧИСТАЯ (кроме сборки файла в памяти)."""
    from docx import Document

    cur = (order.get("currency") or "").upper()
    doc = Document()
    created = str(order.get("created_at") or "")[:10]
    doc.add_heading(f"Счёт № {order['id']}" + (f" от {created}" if created else ""), level=1)
    if order.get("company_name"):
        doc.add_paragraph(f"Продавец: {order['company_name']}")
    buyer = (order.get("customer_name") or "").strip()
    if order.get("customer_username"):
        buyer = f"{buyer} (@{order['customer_username']})".strip()
    if buyer:
        doc.add_paragraph(f"Покупатель: {buyer}")
    rows = lines(order)
    table = doc.add_table(rows=1, cols=4)
    table.style = "Table Grid"
    for cell, title in zip(table.rows[0].cells, ("Товар", "Кол-во", f"Цена, {cur}", f"Сумма, {cur}")):
        cell.text = title
    for name, qty, price, total in rows:
        c = table.add_row().cells
        c[0].text, c[1].text, c[2].text, c[3].text = name, str(qty), _money(price), _money(total)
    disc = int(order.get("discount_cents") or 0)
    if disc:
        doc.add_paragraph(f"Скидка: {_money(disc)} {cur}")
    ship = int(order.get("total_cents") or 0) + disc - sum(r[3] for r in rows)
    if ship > 0 and "_delivery" in str(order.get("contact") or ""):
        doc.add_paragraph(f"Доставка: {_money(ship)} {cur}")
    doc.add_paragraph(f"Итого к оплате: {_money(int(order.get('total_cents') or 0))} {cur}").runs[0].bold = True
    if (order.get("payment_details") or "").strip():
        doc.add_paragraph("Как оплатить:")
        doc.add_paragraph(order["payment_details"].strip())
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


async def for_actor(pool, actor_id: int, order_id: int) -> Optional[dict]:
    """Заказ, если нажавший — владелец или его команда на этом боте."""
    from services import sales_desk

    row = await pool.fetchrow(_ORDER_SQL, int(order_id))
    if not row or not await sales_desk.can_act(pool, int(actor_id), int(row["bot_id"])):
        return None
    return dict(row)
