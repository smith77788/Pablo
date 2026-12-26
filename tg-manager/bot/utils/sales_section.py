"""Кнопки раздела «Продажи» в боте.

Два входа, продавца и покупателя, стоят первыми и работают сразу после регистрации:
без своего бота, аккаунта и подписки. Остальное — прежние действия раздела.
"""
from __future__ import annotations


def buttons() -> list[tuple[str, object]]:
    from bot.callbacks import BmCb, ContactsHubCb, RefCb, StarsCb
    return [
        ("🛍 Хочу продавать", "sh:my"),
        ("🛒 Хочу купить", "pc:o"),
        ("💸 Забытые деньги", "fm:o"),
        ("💬 Ответы оператора", BmCb(action="pick_bot_for", sub="relay")),
        ("📇 Контакты и сделки", ContactsHubCb(action="menu")),
        ("⭐ Звёзды", StarsCb(action="menu")),
        ("👥 Рефералы", RefCb(action="menu")),
    ]
