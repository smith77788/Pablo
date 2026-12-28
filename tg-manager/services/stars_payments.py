"""Оплата звёздами Telegram (XTR) в магазине услуг и на платном входе в сообщества.

Решение владельца платформы (26.12.2026): Infragram не берёт оплату звёздами.
Магазин «Услуги и поставщики» и платный вход в сообщества переведены на USDT
(services/usdt_checkout.py). Код оплаты звёздами не удалён: его включает
переменная окружения STARS_PAYMENTS_ENABLED=1, если решение поменяется.

Что продолжает работать и при выключенном рубильнике: уже выставленные счета в
звёздах проходят проверку и засчитываются (pre_checkout / successful_payment),
возвраты звёзд по старым заказам, уже оплаченный доступ. Подписка Infragram
управляется своим списком способов (services/sub_pay_methods.py).
"""
from __future__ import annotations

ENV = "STARS_PAYMENTS_ENABLED"
OFF_TEXT = "Оплата звёздами Telegram отключена: платите в USDT (TRC-20)."


def enabled() -> bool:
    """Можно ли выставлять НОВЫЕ счета в звёздах. По умолчанию — нельзя."""
    from config import env_text
    return env_text(ENV, "").strip().lower() in ("1", "true", "yes", "on")
