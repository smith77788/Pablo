"""Слова продавца с печатью: клиент видит, что цена сверена с прайсом магазина.

ЗАЧЕМ. ИИ-продавец, который знает больше покупателя, склонен вводить в
заблуждение, и покупателю нечем проверить его слова. Площадка уже сверяет
каждую сумму ответа с прайсом (services/sales_guard) и не пропускает
выдуманные цены. Печать делает эту проверку видимой: строка под ответом
говорит клиенту, что цена проверена по прайсу, а не названа на глаз.

Печать ставится, только если в ответе есть сумма и ВСЕ суммы сошлись с
прайсом. Без ИИ. ЧИСТАЯ, кроме вызова sales_guard (тоже чистого).
"""
from __future__ import annotations

SEAL = "✓ Цена сверена с прайсом магазина"


def seal_line(reply: str, persona: dict, products: list[dict], delivery: list[dict] | None,
              promos: list[dict] | None, context: str = "") -> str | None:
    from services import sales_guard
    if not persona.get("price_seal", True) or not persona.get("disclose_prices", True):
        return None
    if not reply or SEAL in reply or not sales_guard.extract_prices(reply):
        return None
    if sales_guard.check_prices(reply, persona, products, delivery, promos, context=context):
        return None
    return SEAL
