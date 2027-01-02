"""Все данные CRM одним архивом (план CRM, Ф2 «Бизнес, который нельзя
убить», первая версия).

Владелец в любой момент может забрать свои данные и уйти в другую
систему: клиенты, сделки, обещания, желания, заказы и товары — по CSV на
таблицу в одном ZIP. Кнопка под книгой продаж, файл получает только
нажавший и только по своему бизнесу.

Клиенты — только те, кто сам писал бизнесу или его боту или уже есть в
воронке, обещаниях и желаниях CRM. Без ИИ.
"""
from __future__ import annotations

import io
import logging
import zipfile

log = logging.getLogger(__name__)

MAX_ROWS = 50000

# Клиенты бизнеса: в воронке, в обещаниях или желаниях, либо писали боту.
_OWN = """(
    uc.id IN (SELECT contact_id FROM contact_crm WHERE owner_id = $1)
 OR uc.id IN (SELECT contact_id FROM crm_promises WHERE owner_id = $1)
 OR uc.id IN (SELECT contact_id FROM crm_wishes WHERE owner_id = $1)
 OR uc.telegram_user_id IN (SELECT customer_chat_id FROM bot_sales_dialogs WHERE owner_id = $1))"""

QUERIES = {
    "clients.csv": f"""
SELECT uc.id, uc.first_name, uc.last_name, uc.username, uc.company,
       uc.phones::text AS phones, uc.emails::text AS emails, uc.notes, uc.created_at
  FROM unified_contacts uc WHERE uc.owner_id = $1 AND {_OWN}
 ORDER BY uc.created_at LIMIT {MAX_ROWS}""",
    "deals.csv": f"""
SELECT contact_id, stage, deal_value, currency, next_reminder_at, next_reminder_text,
       last_interaction_at, created_at
  FROM contact_crm WHERE owner_id = $1 ORDER BY created_at LIMIT {MAX_ROWS}""",
    "promises.csv": f"""
SELECT contact_id, who, text, due_at, status, created_at
  FROM crm_promises WHERE owner_id = $1 ORDER BY created_at LIMIT {MAX_ROWS}""",
    "wishes.csv": f"""
SELECT contact_id, item, kind, want_price, status, created_at
  FROM crm_wishes WHERE owner_id = $1 ORDER BY created_at LIMIT {MAX_ROWS}""",
    "orders.csv": f"""
SELECT id, created_at, customer_name, customer_username, items::text AS items,
       total_cents, currency, status, paid_at
  FROM bot_sales_orders WHERE owner_id = $1 ORDER BY created_at LIMIT {MAX_ROWS}""",
    "products.csv": f"""
SELECT name, sku, price_cents, currency, in_stock, is_active
  FROM bot_sales_products WHERE owner_id = $1 ORDER BY id LIMIT {MAX_ROWS}""",
}

_README = ("Все данные CRM вашего бизнеса из Infragram.\n"
           "Файлы CSV, разделитель «;», кодировка UTF-8.\n\n"
           "Внутри:\n{files}\n")


def _csv(rows: list[dict]) -> bytes:
    from services.security import safe_csv_writer

    buf = io.StringIO()
    w = safe_csv_writer(buf, delimiter=";")
    if rows:
        cols = list(rows[0].keys())
        w.writerow(cols)
        for r in rows:
            w.writerow(["" if r.get(c) is None else str(r.get(c)) for c in cols])
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


def to_zip(tables: dict[str, list[dict]], *, unavailable: tuple[str, ...] = ()) -> bytes:
    """ZIP с CSV на таблицу и README. ЧИСТАЯ (сборка в памяти)."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, rows in tables.items():
            z.writestr(name, _csv(rows))
        files = "\n".join(f"- {n}: {len(r)} строк" for n, r in tables.items()) or ("- нет успешно выгруженных таблиц" if unavailable else "- нет данных")
        readme = _README.format(files=files)
        if unavailable:
            readme = readme.replace("Все данные CRM", "Неполная выгрузка CRM", 1)
            readme += "\nНе выгружены: " + ", ".join(unavailable) + ". Повторите выгрузку позднее.\n"
        limited = [name for name, rows in tables.items() if len(rows) >= MAX_ROWS]
        if limited:
            readme = readme.replace("Все данные CRM", "Выгрузка CRM", 1)
            readme += "\nДостигнут лимит строк; полнота не подтверждена: " + ", ".join(limited) + ".\n"
        z.writestr("README.txt", readme)
    return out.getvalue()


async def build(pool, owner_id: int) -> bytes:
    tables: dict[str, list[dict]] = {}
    unavailable = []
    for name, sql in QUERIES.items():
        try:
            tables[name] = [dict(r) for r in await pool.fetch(sql, int(owner_id))]
        except Exception:
            # Database exceptions can include private row values. Report only
            # the fixed table label; never log exception text or traceback.
            log.warning("crm_export_all: %s не выгружена", name)
            unavailable.append(name)
    return to_zip(tables, unavailable=tuple(unavailable))
