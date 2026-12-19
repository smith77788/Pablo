"""Предохранитель скидки в CRM (план CRM, пункт 6, первая версия).

Потолок скидки владелец уже задаёт боту-продавцу («скидка без оператора не
больше N%», bot_sales_personas.discount_max_percent). Здесь тот же потолок
защищает и людей, и подсказки CRM:

* ответ менеджера клиенту с обещанием скидки выше потолка получает
  предупреждение до отправки (services/crm_presend) — отправить или нет,
  решает менеджер;
* «Что сделать дальше» не предлагает скидку выше потолка: потолок идёт в
  промпт жёстким правилом, а черновик, который его всё же нарушил, заменяется
  подсказкой по правилам.

Действующие промокоды владельца — не нарушение. Потолок не задан — правило
выключено, ничего не придумываем. Никакой автоматической скидки клиенту.
Без ИИ: регулярка и SQL.
"""
from __future__ import annotations

from typing import Optional

from services import sales_guard

_CEILING_SQL = ("SELECT MAX(discount_max_percent) FROM bot_sales_personas "
                "WHERE owner_id = $1 AND discount_max_percent > 0")
_PROMOS_SQL = ("SELECT DISTINCT percent FROM bot_sales_promos WHERE owner_id = $1 AND is_active "
               "AND (expires_at IS NULL OR expires_at > NOW()) AND percent > 0")


def mentions_percent(text: str) -> bool:
    return bool(sales_guard._PCT_RE.search(text or ""))


def over(text: str, ceiling: Optional[int], promos: list[int]) -> list[int]:
    """Проценты скидки в тексте выше потолка. Пусто — всё в порядке. ЧИСТАЯ."""
    if not ceiling:
        return []
    return sales_guard.check_discount(text, {"discount_max_percent": ceiling},
                                      [{"percent": p} for p in promos])


def warning(text: str, ceiling: Optional[int], promos: list[int]) -> list[str]:
    """Замечание менеджеру. ЧИСТАЯ."""
    bad = over(text, ceiling, promos)
    if not bad:
        return []
    return [f"Скидка {max(bad)}% — больше вашего потолка {ceiling}%. "
            "Маржа может уйти в минус: проверьте перед отправкой"]


def prompt_line(ceiling: Optional[int]) -> Optional[str]:
    if not ceiling:
        return None
    return f"Скидку больше {ceiling}% не предлагать: это потолок владельца. Без скидки — лучше."


async def limits(pool, owner_id: int) -> tuple[Optional[int], list[int]]:
    """(потолок или None, проценты действующих промокодов)."""
    ceiling = await pool.fetchval(_CEILING_SQL, int(owner_id))
    promos = [int(r["percent"]) for r in await pool.fetch(_PROMOS_SQL, int(owner_id))]
    return (int(ceiling) if ceiling else None), promos
