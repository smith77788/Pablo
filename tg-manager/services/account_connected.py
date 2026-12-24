"""Что ставится в очередь сразу после подключения аккаунта (database/repos/accounts).

Один вход для общей записи аккаунта, чтобы её файл (замороженный монолит) не рос
с каждой новой фоновой задачей подключения:
  • синхронизация контактов «как с устройства» — каждому подключению, в том числе
    переимпорту (services/contacts_hub/device_sync, решение владельца 11.10.2026);
  • бот Infragram бизнес-ботом (services/account_business_bot, решение владельца
    22.12.2026) — новому аккаунту всегда, переимпорту — если бот на нём ещё не
    стоит (подключённый, в очереди и снятый руками не трогаем).
Обе постановки не бросают: подключение аккаунта от них не зависит.
"""
from __future__ import annotations


async def schedule_for_new_account(pool, owner_id: int, acc_id: int,
                                   created: bool = True) -> None:
    from services import account_business_bot
    from services.contacts_hub import device_sync

    await device_sync.schedule_for_new_account(pool, owner_id, acc_id)
    if created:
        await account_business_bot.schedule_for_new_account(pool, owner_id, acc_id)
    else:
        await account_business_bot.schedule_if_not_connected(pool, owner_id, acc_id)
