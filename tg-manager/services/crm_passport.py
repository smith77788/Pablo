"""Паспорт клиента: что живой оператор должен знать, когда бот передаёт ему
разговор.

ЗАЧЕМ. Бот-продавец переводил клиента на оператора одной строкой «просит живого
оператора» и последним сообщением. Оператор переспрашивал то, что клиент уже
рассказал боту: что хотел, о чём договорились, что обещали. Паспорт — короткая
сводка из CRM: сделка и касания, открытые обещания (services/crm_promises),
что просил, а у бизнеса не было (желания), последнее сообщение клиента.

Без ИИ: собирается за доли секунды из того, что CRM уже знает
(crm_next_step.rule_brief), и не тратит лимит. Пустой — не добавляется.
Только переписка с самим бизнесом; другому бизнесу паспорт не передаётся.
"""
from __future__ import annotations

import html
import logging
from datetime import datetime, timezone
from typing import Optional

log = logging.getLogger(__name__)

MAX_LINES = 5


def render(brief: list[str], wishes: list[dict]) -> Optional[str]:
    """Строки паспорта → HTML для сообщения оператору. ЧИСТАЯ."""
    lines = list(brief or [])
    asked = [w.get("item") for w in (wishes or []) if w.get("item")]
    if asked:
        lines.append("Просил, а нет: " + ", ".join(asked[:3]))
    lines = [x for x in lines if x][:MAX_LINES]
    if not lines:
        return None
    return "📇 <b>Паспорт клиента</b>\n" + "\n".join("• " + html.escape(str(x)[:200]) for x in lines)


async def for_handoff(pool, owner_id: int, telegram_user_id: int) -> Optional[str]:
    """Паспорт по клиенту бота; None — клиента нет в CRM или сказать нечего."""
    from services import crm_next_step
    from services.crm_promises import list_wishes

    try:
        cid = await pool.fetchval(
            "SELECT id FROM unified_contacts WHERE owner_id = $1 AND telegram_user_id = $2 LIMIT 1",
            int(owner_id), int(telegram_user_id))
        if not cid:
            return None
        ctx = await crm_next_step.gather(pool, int(owner_id), str(cid))
        if not ctx:
            return None
        brief = crm_next_step.rule_brief(ctx, datetime.now(timezone.utc))
        wishes = await list_wishes(pool, int(owner_id), str(cid))
        return render(brief, wishes)
    except Exception:
        log.warning("crm_passport: паспорт owner=%s не собрать", owner_id, exc_info=True)
        return None
