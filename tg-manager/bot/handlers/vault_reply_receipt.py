"""Private operator receipt for the already authorised Vault reply path."""
from __future__ import annotations

import html
import logging

from services import vault_service as vault
from services.owner_reason import classify
from services.vault_access import vault_message_owner

from bot.utils.op_helpers import cancel_kb

log = logging.getLogger(__name__)


async def finish_vault_reply(message, bot, pool, uid, chat_id, data, render_card):
    owner = vault_message_owner(message)
    if owner is None or type(uid) is not int or owner != uid:
        return
    try:
        if type(chat_id) not in (int, str):
            raise ValueError("invalid chat")
        chat_id = int(chat_id)
        if not 0 < chat_id <= 2**63 - 1:
            raise ValueError("invalid chat")
    except (TypeError, ValueError, OverflowError):
        await message.answer("⚠️ Не удалось определить диалог. Ответ не отправлялся.",
                             reply_markup=cancel_kb())
        return
    try:
        res = await vault.send_reply(pool, bot, uid, chat_id, message.text or "")
    except Exception as exc:  # noqa: BLE001 - possible delivery, never invite a blind repeat
        log.error("vault reply outcome unknown (%s)", classify(exc).code)
        res = vault.reply_unknown()
    res = vault.reply_receipt(res)
    if not res.get("ok"):
        await message.answer(f"⚠️ {html.escape(str(res.get('error') or 'Не отправлено'))}",
                             parse_mode="HTML", reply_markup=cancel_kb())
        return
    if res.get("archive_recorded") is False:
        await message.answer(
            "✅ Telegram подтвердил отправку. Запись в хранилище не подтверждена — не отправляйте ответ повторно.",
            reply_markup=cancel_kb(),
        )
        return
    try:
        text, markup = await render_card(
            pool, uid, chat_id, data.get("vault_folder") or "all",
            int(data.get("vault_page") or 0))
    except Exception as exc:  # noqa: BLE001 - delivery already confirmed, preserve receipt
        log.warning("vault confirmed reply card unavailable (%s)", classify(exc).code)
        await message.answer(
            "✅ Telegram подтвердил отправку. Не удалось обновить карточку — не отправляйте ответ повторно.",
            reply_markup=cancel_kb(),
        )
        return
    await message.answer("✅ Отправлено.\n\n" + text, parse_mode="HTML",
                         reply_markup=markup)
