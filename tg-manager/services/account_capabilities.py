"""Что аккаунт может делать: базовая оценка возможностей флота.

ЗАЧЕМ. Карточка аккаунта в мини-аппе показывает шесть возможностей (личные
сообщения, инвайт, создание канала и бота, юзернейм, 2FA) и суточные лимиты
из таблицы `account_capabilities`. Заполнял её ровно один обработчик бота
(«🔄 Обновить возможности» в разделе аналитики инфраструктуры): без него
карточка у всего флота честно, но вечно писала «Не проверено».

ПРАВИЛА. Оценка базовая и названа базовой: она делается по `acc_status` и
`trust_score`, без единого запроса в Telegram. Точную проверку делает
«Проверить все» в разделе аккаунтов — здесь её не подменяем и ничего о
реальных правах аккаунта не выдумываем.
"""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)

_UPSERT = """INSERT INTO account_capabilities(
                 account_id, owner_id, can_invite, can_dm,
                 can_create_channel, daily_dm_limit, last_discovery
             ) VALUES ($1,$2,$3,$4,$5,$6,NOW())
             ON CONFLICT(account_id) DO UPDATE
             SET can_invite=$3, can_dm=$4, can_create_channel=$5,
                 daily_dm_limit=$6, last_discovery=NOW()"""


def estimate(acc_status: str | None, trust_score: float | None) -> dict:
    """Базовая оценка по статусу и доверию. ЧИСТАЯ."""
    status = (acc_status or "active").strip().lower()
    trust = float(trust_score if trust_score is not None else 1.0)
    active = status == "active"
    return {
        "can_dm": active and trust >= 0.3,
        "can_invite": active and trust >= 0.5,
        "can_create_channel": active and trust >= 0.2,
        "daily_dm_limit": 50 if trust >= 0.7 else (20 if trust >= 0.4 else 5),
    }


async def discover(pool, owner_id: int) -> dict:
    """Переоценить возможности живых аккаунтов владельца. Возвращает итог.

    Одной пачкой: поштучный upsert на флоте в тысячи аккаунтов держал ответ
    на кнопку секундами.
    """
    rows = await pool.fetch(
        "SELECT id, acc_status, trust_score FROM tg_accounts "
        "WHERE owner_id=$1 AND is_active=TRUE", int(owner_id))
    caps = []
    for acc in rows:
        e = estimate(acc["acc_status"], acc["trust_score"])
        caps.append((acc["id"], int(owner_id), e["can_invite"], e["can_dm"],
                     e["can_create_channel"], e["daily_dm_limit"]))
    if not caps:
        return {"accounts": 0, "updated": 0, "basic": True}
    await pool.executemany(_UPSERT, caps)
    return {"accounts": len(rows), "updated": len(caps), "basic": True}
