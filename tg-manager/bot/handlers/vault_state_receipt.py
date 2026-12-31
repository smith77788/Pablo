"""Receipt-aware handling for existing Vault callbacks."""
from __future__ import annotations

import logging

from services.vault_dialogs import DialogStateUnknown

# Preserve the original callback's logging destination and generic fallback.
log = logging.getLogger("bot.handlers.business_vault")


async def callback_failure(cq, uid: int, action: str, exc: Exception,
                           confirmed: bool) -> None:
    if confirmed:
        log.warning("vault_dialog_state_callback_display_failed")
        await cq.answer("Состояние сохранено, но карточка не обновилась. "
                        "Не повторяйте действие — откройте диалог заново.", show_alert=True)
        return
    if isinstance(exc, DialogStateUnknown):
        log.warning("vault_dialog_state_callback_unknown code=%s", exc.code)
        await cq.answer("Изменение состояния не подтверждено. Обновите данные диалога.",
                        show_alert=True)
        return
    # All other callback failures keep their prior behavior.
    log.exception("vault cb failed owner=%s action=%s", uid, action)
    await cq.answer("Не получилось, попробуйте ещё раз", show_alert=True)
