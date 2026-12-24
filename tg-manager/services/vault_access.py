"""Хранилище: кому и где можно показывать переписку.

Вынесено из bot/handlers/business_vault.py (хендлер заморожен по размеру,
deploy/scripts/code_quality_gate.py). Архив переписки открывается только
проверенному владельцу и только в его личном чате с ботом: не в группе, не
через inline-сообщение, не через бизнес-подключение и не по недоступному
(InaccessibleMessage) сообщению.
"""
from __future__ import annotations


def vault_owner(actor) -> int | None:
    uid = getattr(actor, "id", None)
    return uid if type(uid) is int and uid > 0 and getattr(actor, "is_bot", None) is False else None


def own_vault_dm(message, uid: int | None) -> bool:
    """Only an accessible bot DM with the verified Telegram actor can show Vault data."""
    chat = getattr(message, "chat", None)
    chat_id = getattr(chat, "id", None)
    date = getattr(message, "date", None)
    return (
        type(uid) is int and uid > 0
        and getattr(chat, "type", None) == "private"
        and type(chat_id) is int and chat_id == uid
        and getattr(message, "business_connection_id", None) is None
        and date is not None and date != 0  # Telegram InaccessibleMessage
    )


def vault_message_owner(message) -> int | None:
    """Проверенный владелец, если сообщение пришло в его личку с ботом."""
    uid = vault_owner(getattr(message, "from_user", None))
    return uid if own_vault_dm(message, uid) else None


def vault_callback_owner(cq) -> int | None:
    """То же для нажатия: inline-сообщение вне лички не открывает архив."""
    if getattr(cq, "inline_message_id", None) is not None:
        return None
    uid = vault_owner(getattr(cq, "from_user", None))
    return uid if own_vault_dm(getattr(cq, "message", None), uid) else None
