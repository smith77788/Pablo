"""Проверка ответа менеджера до отправки клиенту (релей бота).

ЗАЧЕМ. Менеджер отвечает клиенту «ответом» на пересланное сообщение, и ответ
сразу уходит от имени бота. «Есть 5 штук», когда в каталоге 2, или «пришлём
завтра», когда прошлое обещание этому клиенту уже просрочено, — клиент узнаёт
об ошибке раньше владельца. Здесь — сверка до отправки, без ИИ и за доли
секунды:

* количество: в ответе «есть 5 шт.» про товар каталога (bot_sales_products),
  а в остатке меньше, или товар отмечен «нет в наличии»;
* скидка: процент выше потолка владельца, а при загрузке выше обычной —
  любая скидка (services/crm_discount_guard);
* срок: в ответе обещание со сроком («завтра», «в пятницу», «через 2 дня»), а
  у клиента уже есть просроченное наше обещание (services/crm_promises).

ПРАВИЛА. Только предупреждение менеджеру: отправить как есть или не
отправлять решает он (bot/handlers/crm_presend.py). Без замечаний ответ уходит
сразу, как раньше, — лишней кнопки нет. Сбой проверки не держит ответ.
"""
from __future__ import annotations

import html
import logging
import re
from typing import Optional

from services.crm_promises import BROKEN_SQL

log = logging.getLogger(__name__)

# Наши просроченные обещания этому клиенту (по Telegram id из релея).
_OVERDUE_SQL = f"""
SELECT p.text, to_char(p.due_at AT TIME ZONE COALESCE(ns.tz, 'Europe/Moscow'), 'DD.MM') AS due_day
  FROM crm_promises p
  JOIN unified_contacts uc ON uc.id = p.contact_id AND uc.owner_id = p.owner_id
  LEFT JOIN notification_settings ns ON ns.user_id = p.owner_id
 WHERE p.owner_id = $1 AND uc.telegram_user_id = $2 AND p.who = 'us' AND {BROKEN_SQL}
 ORDER BY p.due_at LIMIT 5
"""

_WORD = re.compile(r"[a-zа-яё0-9]+", re.I)
# «есть 5», «в наличии 3», «5 шт», «5 штук», «5 pcs»
_QTY = re.compile(
    r"(?:(?:есть|в\s+наличии|осталось|остал[оа]сь|имеется|отправим|отгрузим|привез[её]м)\s+(\d{1,5}))"
    r"|(?:(\d{1,5})\s*(?:шт\.?|штук[аи]?|pcs|единиц[аы]?|упаков\w*|пар[аы]?)\b)", re.I)
_DUE = re.compile(
    r"\b(?:сегодня|завтра|послезавтра|на\s+этой\s+неделе|до\s+конца\s+(?:дня|недели)|"
    r"в\s+(?:понедельник|вторник|среду|четверг|пятницу|субботу|воскресенье)|"
    r"через\s+\d{1,2}\s*(?:дн|час|недел)\w*|до\s+\d{1,2}[./]\d{1,2})", re.I)


def _stems(text: str) -> set[str]:
    return {w[:5] for w in _WORD.findall((text or "").lower()) if len(w) >= 4 and not w.isdigit()}


def quantities(text: str) -> list[int]:
    """Числа штук, которые ответ называет. ЧИСТАЯ."""
    out = []
    for m in _QTY.finditer(text or ""):
        n = m.group(1) or m.group(2)
        if n:
            out.append(int(n))
    return out


def has_due(text: str) -> bool:
    """Есть ли в ответе обещание со сроком. ЧИСТАЯ."""
    return bool(_DUE.search(text or ""))


def mentioned(text: str, products: list[dict]) -> list[dict]:
    """Товары каталога, о которых ответ, скорее всего, говорит. ЧИСТАЯ.

    Артикул целиком или большая часть значимых слов названия (по первым пяти
    буквам: «футболку» ~ «футболка»). Сомнительное совпадение не берём:
    ложное предупреждение учит менеджера его не читать."""
    low = (text or "").lower()
    words = _stems(low)
    out = []
    for p in products or []:
        sku = str(p.get("sku") or "").strip().lower()
        if len(sku) >= 3 and re.search(r"(?<![a-z0-9])" + re.escape(sku) + r"(?![a-z0-9])", low):
            out.append(p)
            continue
        name = _stems(str(p.get("name") or ""))
        if name and len(name & words) >= max(1, (len(name) * 2 + 2) // 3):
            out.append(p)
    return out


def stock_warnings(text: str, products: list[dict]) -> list[str]:
    """Замечания по остатку. ЧИСТАЯ."""
    hits = mentioned(text, products)
    if len(hits) != 1:
        # Ноль — не о каталоге; два и больше — непонятно, к чему число.
        return []
    p = hits[0]
    name = str(p.get("name") or "товар")
    qty = quantities(text)
    if p.get("in_stock") is False:
        return [f"«{name}» в каталоге отмечен как нет в наличии"]
    stock = p.get("stock_qty")
    if stock is not None and qty and max(qty) > int(stock):
        return [f"«{name}»: в ответе {max(qty)} шт., а в каталоге {int(stock)}"]
    return []


def promise_warnings(text: str, overdue: list[dict]) -> list[str]:
    """Замечание о просроченном обещании этому клиенту. ЧИСТАЯ."""
    if not overdue or not has_due(text):
        return []
    p = overdue[0]
    due = p.get("due_day") or ""
    more = f" и ещё {len(overdue) - 1}" if len(overdue) > 1 else ""
    return [f"Этому клиенту уже обещали и не сделали: «{p.get('text') or ''}»"
            + (f" (срок {due})" if due else "") + more]


def warning_text(warnings: list[str]) -> Optional[str]:
    """Сообщение менеджеру. ЧИСТАЯ."""
    if not warnings:
        return None
    return ("⚠️ <b>Проверьте перед отправкой</b>\n"
            + "\n".join("• " + html.escape(w) for w in warnings)
            + "\n\nОтвет ещё не ушёл клиенту.")


async def check(pool, owner_id: int, client_user_id: int, text: str) -> list[str]:
    """Замечания к ответу. Сбой — без замечаний: проверка не держит ответ."""
    out: list[str] = []
    try:
        if quantities(text):
            rows = await pool.fetch(
                "SELECT name, sku, in_stock, stock_qty FROM bot_sales_products "
                "WHERE owner_id = $1 AND is_active LIMIT 500", int(owner_id))
            out += stock_warnings(text, [dict(r) for r in rows])
    except Exception:
        log.debug("crm_presend: каталог не прочитан owner=%s", owner_id, exc_info=True)
    try:
        if has_due(text):
            rows = await pool.fetch(_OVERDUE_SQL, int(owner_id), int(client_user_id))
            out += promise_warnings(text, [dict(r) for r in rows])
    except Exception:
        log.debug("crm_presend: обещания не прочитаны owner=%s", owner_id, exc_info=True)
    try:
        from services import crm_discount_guard as dg
        if dg.mentions_percent(text):
            ceiling, promos = await dg.limits(pool, owner_id)
            out += dg.warning(text, ceiling, promos) or dg.load_warning(text, *await dg.load(pool, owner_id), promos)
    except Exception:
        log.debug("crm_presend: потолок скидки не прочитан owner=%s", owner_id, exc_info=True)
    return out
