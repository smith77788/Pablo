"""Слово как репутация: держит ли бизнес договорённости.

ЗАЧЕМ. Отзывы можно накрутить, а договорённость, которую подтвердили обе
стороны (services/deal_pacts: клиент сам нажал «Верно»), — нет. Если
продавец потом выполнил её к сроку, это факт, а не мнение. Из таких фактов
складывается единственная репутация, которую нельзя купить: «выполнил
вовремя 12 из 13 договорённостей».

КАК. Считаются только договорённости со статусом agreed. По каждой смотрим
наше обещание, созданное из неё (deal_pacts.us_promise_id):
  • сдержано — отмечено выполненным не позже суток после срока (или срока нет);
  • нарушено — выполнено позже, отменено владельцем или срок прошёл больше
    суток назад, а обещание всё ещё открыто. Отмена считается нарушением:
    иначе неудобную договорённость можно было бы просто стереть;
  • в работе — срок ещё не прошёл.
Показываем, только когда закрыто не меньше MIN_CLOSED договорённостей:
на трёх сделках цифра ничего не говорит.

КТО ВИДИТ. Владелец — в карточке клиента. Вторая сторона — строкой в
сообщении с договорённостью на подтверждение (оно и так за рубильником
DEAL_PACT_SEND_ENABLED). Считается по одному бизнесу; данные клиентов
сюда не попадают и между бизнесами не сводятся.
"""
from __future__ import annotations

import logging
from typing import Optional

log = logging.getLogger(__name__)

MIN_CLOSED = 5          # срок + сутки — ещё «вовремя» (INTERVAL '1 day' в _SQL)

_SQL = """
SELECT
  COUNT(*) FILTER (WHERE pr.status = 'done'
                   AND (pr.due_at IS NULL OR pr.updated_at <= pr.due_at + INTERVAL '1 day')) AS kept,
  COUNT(*) FILTER (WHERE (pr.status = 'done' AND pr.due_at IS NOT NULL
                          AND pr.updated_at > pr.due_at + INTERVAL '1 day')
                   OR pr.status = 'cancelled'
                   OR (pr.status IN ('open', 'check') AND pr.due_at IS NOT NULL
                       AND pr.due_at + INTERVAL '1 day' < NOW())) AS broken,
  COUNT(*) FILTER (WHERE pr.status IN ('open', 'check')
                   AND (pr.due_at IS NULL OR pr.due_at + INTERVAL '1 day' >= NOW())) AS pending
FROM deal_pacts dp
JOIN crm_promises pr ON pr.id = dp.us_promise_id AND pr.owner_id = dp.owner_id
WHERE dp.owner_id = $1 AND dp.status = 'agreed'
"""


def score(kept: int, broken: int, pending: int = 0) -> dict:
    """Счёт слова. ЧИСТАЯ."""
    kept, broken, pending = int(kept or 0), int(broken or 0), int(pending or 0)
    closed = kept + broken
    shown = closed >= MIN_CLOSED
    return {"kept": kept, "broken": broken, "pending": pending, "closed": closed, "shown": shown,
            "line": (f"Слово держит: {kept} из {closed} договорённостей выполнены вовремя"
                     if shown else None)}


def client_line(rep: Optional[dict]) -> Optional[str]:
    """Строка для второй стороны или None. ЧИСТАЯ."""
    if not rep or not rep.get("shown"):
        return None
    return f"У продавца {rep['kept']} из {rep['closed']} договорённостей, подтверждённых клиентами, выполнены вовремя."


async def for_owner(pool, owner_id: int) -> dict:
    r = await pool.fetchrow(_SQL, int(owner_id))
    r = dict(r) if r else {}
    return score(r.get("kept"), r.get("broken"), r.get("pending"))


async def safe_for_owner(pool, owner_id: int) -> Optional[dict]:
    """Сбой — без репутации, а не без сообщения."""
    try:
        return await for_owner(pool, owner_id)
    except Exception:
        log.warning("pact_reputation: не посчиталось owner=%s", owner_id, exc_info=True)
        return None
