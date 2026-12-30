"""Автор пересланного сообщения: кто это и какого типа (дата создания, выбор действий)."""
from __future__ import annotations

from aiogram.types import (
    MessageOriginChannel,
    MessageOriginChat,
    MessageOriginHiddenUser,
    MessageOriginUser,
)


def forward_entity(origin) -> dict | None:
    """Автор пересланного: {id, type, name, username}; {"hidden": имя} — автор скрыт;
    None — не разобрать. ЧИСТАЯ."""
    if isinstance(origin, MessageOriginUser):
        user = origin.sender_user
        return {"id": user.id, "type": "bot" if user.is_bot else "user",
                "name": user.full_name or "", "username": user.username}
    if isinstance(origin, MessageOriginChannel):
        chat = origin.chat
        return {"id": chat.id, "type": "channel", "name": chat.title or "", "username": chat.username}
    if isinstance(origin, MessageOriginChat):
        chat = origin.sender_chat
        ctype = chat.type
        etype = "supergroup" if ctype == "supergroup" else "group" if ctype == "group" else "channel"
        return {"id": chat.id, "type": etype, "name": chat.title or "",
                "username": getattr(chat, "username", None)}
    if isinstance(origin, MessageOriginHiddenUser):
        return {"hidden": origin.sender_user_name or "Скрытый пользователь"}
    return None
