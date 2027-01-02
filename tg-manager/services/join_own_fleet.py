"""Заявки на вступление от СВОИХ аккаунтов флота принимаются сами.

Владелец жмёт «Вступить флотом» в своём закрытом чате (вход по заявкам), и
аккаунты флота подают заявки. Главный бот — админ этого чата — раньше только
присылал владельцу уведомления «Одобрить / Отклонить» по каждой, и свои же
аккаунты оставались за дверью, пока владелец не нажмёт пять кнопок.

Теперь заявка, поданная активным аккаунтом из флота владельца ЭТОГО чата,
одобряется ботом сразу. Чужие люди по-прежнему идут владельцу на решение:
сравнение строго по номеру пользователя Telegram (`tg_accounts.tg_user_id`), а
если номер у аккаунта ещё не сохранён — по его юзернейму.
"""
from __future__ import annotations

import logging
from typing import Any, Optional

log = logging.getLogger(__name__)

_OWN_ACCOUNT = """
SELECT owner_id FROM tg_accounts
WHERE owner_id = ANY($1::bigint[]) AND is_active IS TRUE
  AND (tg_user_id = $2
       OR ($3 <> '' AND (tg_user_id IS NULL OR tg_user_id = 0)
           AND lower(ltrim(coalesce(username, ''), '@')) = $3))
LIMIT 1
"""


async def own_fleet_owner(pool, owners: list[int], user_id: int, username: str = "") -> Optional[int]:
    """Владелец чата, чьему флоту принадлежит пользователь, или None."""
    owners = [int(o) for o in owners or () if int(o or 0) > 0]
    if not owners or not user_id:
        return None
    uname = (username or "").strip().lstrip("@").lower()
    try:
        v = await pool.fetchval(_OWN_ACCOUNT, owners, int(user_id), uname)
    except Exception:
        log.debug("own_fleet_owner", exc_info=True)
        return None
    return int(v) if v else None


async def approve_if_own(pool, bot, owners: list[int], cjr: dict[str, Any]) -> bool:
    """Одобрить заявку, если её подал аккаунт флота владельца чата.

    True — заявка одобрена и уведомлять владельца не нужно. False — заявка
    чужая или Telegram не дал одобрить (например, у бота нет права
    «Добавление участников»): тогда владелец получает обычное уведомление."""
    chat_id = int((cjr.get("chat") or {}).get("id") or 0)
    user = cjr.get("from") or {}
    user_id = int(user.get("id") or 0)
    if not chat_id or not user_id:
        return False
    owner = await own_fleet_owner(pool, owners, user_id, user.get("username") or "")
    if not owner:
        return False
    try:
        await bot.approve_chat_join_request(chat_id, user_id)
    except Exception as e:  # noqa: BLE001 — без права одобрить решит владелец по кнопке
        log.info("join_own_fleet: не удалось одобрить заявку своего аккаунта chat=%s user=%s: %s",
                 chat_id, user_id, str(e)[:160])
        return False
    log.info("join_own_fleet: одобрена заявка своего аккаунта owner=%s chat=%s user=%s",
             owner, chat_id, user_id)
    return True
