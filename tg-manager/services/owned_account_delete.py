"""Удаление своих аккаунтов списком — одна дверь для бота.

Бот удалял «мёртвые» и «истёкшие» аккаунты двумя одинаковыми циклами прямо в
обработчике, мимо сигнала владельцу, который мини-апп шлёт после каждого
удаления. Здесь цикл один: удалить только свои, записать ручное действие,
посчитать реально удалённые и послать владельцу сигнал (services/owner_guard).
"""
from __future__ import annotations

import logging

from services.logger import log_exc_swallow

log = logging.getLogger(__name__)


async def delete_owned(pool, owner_id: int, ids, *, what: str) -> int:
    """Удалить аккаунты владельца по id. → сколько удалено на самом деле."""
    from database import db

    deleted = 0
    for acc_id in ids:
        try:
            res = await pool.execute(
                "DELETE FROM tg_accounts WHERE id=$1 AND owner_id=$2", acc_id, owner_id)
            if str(res).endswith(" 0"):
                continue
            await db.record_manual_action(pool, owner_id, "account_delete", target=str(acc_id))
            deleted += 1
        except Exception:
            log_exc_swallow(log, "Ошибка удаления аккаунта из БД", account_id=acc_id)
    if deleted:
        from bot.utils import danger_gate
        danger_gate.done(pool, owner_id, "account_delete", f"{what}: {deleted}")
    return deleted
