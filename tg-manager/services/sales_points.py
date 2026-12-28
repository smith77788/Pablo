"""Точка продаж: бот продавца или магазин внутри Infragram.

Диалоги и заказы продавца лежат под bot_id. У подключённого аккаунта это
−account_id (services/account_sales), у магазина без своего бота
(services/sales_shop) — SHOP_BASE + persona_id: таких номеров у ботов Telegram не
бывает. Кому нужны владелец, подпись или токен точки, читает SQL ниже, а не
managed_bots: иначе заказы магазина для него не существуют.
"""
from __future__ import annotations

from typing import Optional

SHOP_BASE = 10**15

SQL = (
    "(SELECT bot_id, added_by, username, first_name, token, is_active FROM managed_bots UNION ALL "
    f"SELECT {SHOP_BASE} + s.persona_id, sp.owner_id, NULL::text, s.title, NULL::text, sp.is_active "
    "FROM sales_shops s JOIN bot_sales_personas sp ON sp.id = s.persona_id)")


def shop_key(persona_id: int) -> int:
    return SHOP_BASE + int(persona_id)


def is_shop(bot_id) -> bool:
    return int(bot_id or 0) > SHOP_BASE


def persona_of(bot_id: int) -> int:
    return int(bot_id) - SHOP_BASE


def token_of(bot_id: int, stored: Optional[str]) -> Optional[str]:
    """Чем писать клиенту: токен бота, а у магазина — главный бот."""
    if not is_shop(bot_id):
        return stored
    from services import sales_desk
    return sales_desk._main_token()
