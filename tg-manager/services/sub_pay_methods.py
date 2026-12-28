"""Какими способами сейчас можно оплатить подписку Infragram.

Решение владельца 26.12.2026: подписку оплачивают только в USDT (TRC-20).
Карта, TON и Stars для подписки выключены, но их код, настройки и обработчики
остаются в bot/handlers/subscription.py: счета, выставленные до выключения,
оплачиваются и подтверждаются как раньше, автопродление Stars у тех, кто его
уже оформил, продлевается и отключается.

Вернуть способ — перечислить его в переменной окружения SUB_PAY_METHODS через
запятую: USDT_TRC20, TON, XTR (Stars, разово и с автопродлением; можно писать
STARS), CARD. Пустая переменная или одни опечатки — только USDT, чтобы ошибка в
переменной не выключила оплату целиком. Касается только новых счетов подписки:
оплаты сообщества, маркета и ботов клиентов это не трогает.
"""
from __future__ import annotations

from config import env_text

ENV = "SUB_PAY_METHODS"
USDT = "USDT_TRC20"
TON = "TON"
STARS = "XTR"
STARS_SUB = "XTR_SUB"
CARD = "CARD"
DEFAULT: tuple[str, ...] = (USDT,)
KNOWN: tuple[str, ...] = (USDT, TON, STARS, CARD)
NAMES: dict[str, str] = {USDT: "USDT (TRC-20)", TON: "TON", STARS: "Telegram Stars",
                         CARD: "карта"}
_SHORT: dict[str, str] = {USDT: "USDT", TON: "TON", STARS: "Stars", CARD: "Карта"}


def methods() -> tuple[str, ...]:
    """Способы, которыми сейчас можно выставить НОВЫЙ счёт подписки."""
    picked: list[str] = []
    for part in env_text(ENV).replace(";", ",").split(","):
        m = part.strip().upper()
        m = STARS if m == "STARS" else m
        if m in KNOWN and m not in picked:
            picked.append(m)
    return tuple(picked) or DEFAULT


def on(currency: str) -> bool:
    """Можно ли выставить новый счёт подписки в этой валюте. XTR_SUB = Stars."""
    return (STARS if currency == STARS_SUB else currency) in methods()


def switched_off(currency: str) -> bool:
    """Известный способ оплаты подписки, который сейчас выключен."""
    return currency in (*KNOWN, STARS_SUB) and not on(currency)


def label() -> str:
    """Включённые способы для экранов: «USDT (TRC-20)»."""
    return ", ".join(NAMES[m] for m in methods())


def refused_text() -> str:
    """Ответ на кнопку выключенного способа (alert, до 200 символов)."""
    return (f"Этот способ оплаты больше не принимается. Подписка оплачивается: "
            f"{label()}. Откройте /subscription и выберите срок заново.")


def status_line(ready: dict[str, bool] | None = None) -> str:
    """Строка «Оплата: …» экрана подписки: только способы, которые продаются.

    Выключенный способ с галочкой обещал бы оплату, которой нет. Без `ready`
    готовность читается из настроек оплаты подписки.
    """
    if ready is None:
        from bot.handlers import subscription as sh
        ready = {USDT: bool(sh._tron_wallet()), TON: bool(sh._ton_wallet()),
                 STARS: sh._stars_per_usd() > 0, CARD: sh.card_config() is not None}
    return "  ".join(f"{_SHORT[m]} {'✅' if ready.get(m) else '❌'}" for m in methods())


def settings_block() -> str:
    """Что продаётся — первым абзацем «⚙️ Настройка оплаты»."""
    off = [NAMES[m] for m in KNOWN if m not in methods()]
    text = f"💳 Подписку сейчас оплачивают: <b>{label()}</b>"
    if off:
        text += (f"\n<i>Выключены для подписки: {', '.join(off)}. Их настройки ниже "
                 "сохранены, но новые счета в них не выставляются.</i>")
    return text


def settings_instruction() -> str:
    """Инструкция «⚙️ Настройка оплаты» под включённые способы."""
    if TON in methods():
        return ("1. Задайте TON или USDT кошелёк\n"
                "2. TON API ключ (необязательно): получить на tonconsole.com\n"
                "3. Курс TON/USD: обновляйте раз в неделю\n\n")
    return "1. Задайте кошелёк USDT (TRC-20)\n\n"
