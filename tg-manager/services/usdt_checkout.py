"""Счета в USDT (TRC-20) для магазина услуг и платного входа в сообщества.

ЗАЧЕМ. Владелец платформы (26.12.2026) убрал оплату звёздами и попросил
перевести магазин «Услуги и поставщики» и платный вход в сообщества на USDT,
сделав оплату максимально быстрой и удобной.

КАК ПЛАТИТ ЧЕЛОВЕК. Получает сумму до цента и адрес кошелька с кнопками
«скопировать», переводит USDT в сети TRC-20 из любого кошелька или биржи, и
всё. Нажимать «я оплатил» не нужно: автопроверка (services/payment_checker)
раз в 30 секунд сверяет переводы на кошелёк и сама засчитывает оплату — заказ
выдаётся со склада, заявка в сообщество принимается.

ЧЕЙ КОШЕЛЁК.
  • Магазин (kind='mp'): кошелёк платформы, тот же, что у подписки
    (TRON_WALLET / «⚙️ Настройка оплаты»): деньги держит площадка до выдачи,
    как и раньше со звёздами.
  • Сообщество (kind='cb'): кошелёк владельца сообщества из его настроек — как
    раньше звёзды шли на бота владельца, а не платформе.

Сумма уникальна среди открытых счетов на этом кошельке (usdt_invoice.allocate,
общая блокировка с подписками): перевод TRC-20 без комментария узнаётся только
по ней. Поздний перевод (после срока счёта, в пределах GRACE_HOURS) тоже
засчитывается: деньги уже ушли.
"""
from __future__ import annotations

import logging
import re

from services import usdt_invoice

log = logging.getLogger(__name__)

KINDS = ("mp", "cb")
NETWORK = "TRC-20 (TRON)"
# Адрес TRON в base58: T + 33 символа без 0, O, I, l.
_TRON_ADDRESS = re.compile(r"T[1-9A-HJ-NP-Za-km-z]{33}\Z")


def valid_wallet(value) -> bool:
    return isinstance(value, str) and bool(_TRON_ADDRESS.fullmatch(value.strip()))


def platform_wallet() -> str:
    """Кошелёк платформы для USDT — тот же источник, что у подписки."""
    try:
        from bot.handlers.subscription import _tron_wallet
        wallet = _tron_wallet()
    except Exception:  # noqa: BLE001 — нет настройки: оплаты в USDT нет
        log.warning("usdt_checkout: кошелёк платформы не прочитан", exc_info=True)
        return ""
    return wallet if valid_wallet(wallet) else ""


def money(amount) -> str:
    return f"{float(amount):.2f}"


async def open_in_tx(conn, *, kind: str, ref: str, buyer_id: int, wallet: str,
                     base_usd: float, ttl_minutes: int) -> dict:
    """Завести счёт внутри транзакции вызывающего. Возвращает строку счёта.

    Повторный вызов с тем же (kind, ref) отдаёт уже открытый счёт: сумма у
    человека не меняется, если он открыл оплату второй раз.
    """
    if kind not in KINDS:
        raise ValueError("Неизвестный вид счёта")
    if not valid_wallet(wallet):
        raise PermissionError("Кошелёк USDT не настроен")
    if base_usd <= 0:
        raise ValueError("Нулевую сумму нельзя оплатить в USDT")
    old = await conn.fetchrow(
        "SELECT * FROM usdt_checkouts WHERE kind=$1 AND ref=$2", kind, str(ref))
    if old:
        return dict(old)
    await usdt_invoice.lock(conn)
    amount = await usdt_invoice.allocate(conn, wallet, base_usd)
    row = await conn.fetchrow(
        """INSERT INTO usdt_checkouts(kind, ref, buyer_id, wallet, amount, expires_at)
           VALUES($1, $2, $3, $4, $5, now() + make_interval(mins => $6::int))
           RETURNING *""",
        kind, str(ref), int(buyer_id), wallet.strip(), amount, int(ttl_minutes))
    return dict(row)


async def get(pool, kind: str, ref) -> dict | None:
    row = await pool.fetchrow(
        "SELECT * FROM usdt_checkouts WHERE kind=$1 AND ref=$2", kind, str(ref))
    return dict(row) if row else None


def public(row: dict | None) -> dict | None:
    """Что показать покупателю: сумма, кошелёк, сеть, срок, статус."""
    if not row:
        return None
    exp = row.get("expires_at")
    return {"amount": money(row["amount"]), "wallet": row["wallet"], "network": NETWORK,
            "status": row["status"], "expires_at": exp.isoformat() if exp else None}


def instructions_html(row: dict) -> str:
    """Короткая инструкция для сообщения в Telegram (HTML)."""
    amount = money(row["amount"])
    return (f"Сумма: <code>{amount}</code> USDT — ровно до цента\n"
            f"Кошелёк: <code>{row['wallet']}</code>\n"
            f"Сеть: <b>{NETWORK}</b>\n\n"
            "По этой сумме мы узнаём ваш перевод, другая сумма сама не засчитается. "
            "Подтверждать ничего не нужно: оплата засчитается сама в течение "
            "пары минут после перевода.")


def copy_buttons(row: dict) -> list[list[dict]]:
    """Кнопки «скопировать» для сообщения бота (Bot API copy_text)."""
    return [[{"text": "📋 Сумма", "copy_text": {"text": money(row["amount"])}},
             {"text": "📋 Адрес кошелька", "copy_text": {"text": row["wallet"]}}]]


async def open_rows(pool) -> list[dict]:
    """Счета, которые автопроверка ещё может подтвердить."""
    await pool.execute(
        "UPDATE usdt_checkouts SET status='expired' WHERE status='pending' AND expires_at < now()")
    rows = await pool.fetch(
        "SELECT * FROM usdt_checkouts WHERE " + usdt_invoice.OPEN_CHECKOUT_SQL
        + " ORDER BY created_at")
    return [dict(r) for r in rows]


async def claim_in_tx(conn, checkout_id: int, tx_hash: str) -> bool:
    """Отметить счёт оплаченным этой транзакцией блокчейна. False — уже отмечен
    или этой транзакцией уже подтверждён другой счёт (здесь или в payments)."""
    await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", tx_hash)
    if await conn.fetchval(
            "SELECT 1 FROM payments WHERE tx_hash=$1 UNION ALL "
            "SELECT 1 FROM usdt_checkouts WHERE tx_hash=$1 AND id<>$2 LIMIT 1",
            tx_hash, checkout_id):
        log.error("usdt_checkout: транзакция %s уже подтвердила другой счёт", tx_hash[:16])
        return False
    return bool(await conn.fetchval(
        """UPDATE usdt_checkouts SET status='confirmed', tx_hash=$2, confirmed_at=now()
            WHERE id=$1 AND confirmed_at IS NULL RETURNING id""", checkout_id, tx_hash))
