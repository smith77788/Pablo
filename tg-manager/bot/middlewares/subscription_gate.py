"""Subscription gate middleware — blocks bot access until user subscribes to required channels."""

from __future__ import annotations
from bot.utils.picker_cap import cap_slice as _cap, cap_note_button as _cap_note
from bot.utils.picker_cap import cap_text as _cap_text, cap_text_append as _cap_text_note
import logging
import os
import time
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from services.logger import log_exc_swallow
from aiogram.types import CallbackQuery, Message, TelegramObject
from aiogram.utils.keyboard import InlineKeyboardBuilder

log = logging.getLogger(__name__)

_gate_enabled: bool = False
_gate_channels: list[dict] = []

# ─── Membership result cache ──────────────────────────────────────────────────
# Keyed by user_id → (expires_at, is_allowed)
# Avoids a Telegram API call on every message/callback.
_gate_cache: dict[int, tuple[float, bool]] = {}
_GATE_CACHE_TTL = 300.0  # seconds — 5 min; reduces Telegram API calls by 5x


def _cache_get(user_id: int) -> bool | None:
    entry = _gate_cache.get(user_id)
    if entry is None:
        return None
    exp, allowed = entry
    if time.monotonic() > exp:
        _gate_cache.pop(user_id, None)
        return None
    return allowed


def _cache_set(user_id: int, allowed: bool) -> None:
    _gate_cache[user_id] = (time.monotonic() + _GATE_CACHE_TTL, allowed)


def _cache_invalidate(user_id: int) -> None:
    _gate_cache.pop(user_id, None)


def set_gate_enabled(value: bool) -> None:
    global _gate_enabled
    _gate_enabled = value


def get_gate_enabled() -> bool:
    return _gate_enabled


def set_gate_channels(channels) -> None:
    global _gate_channels
    _gate_channels = [dict(r) for r in channels]


def get_gate_channels() -> list[dict]:
    return list(_gate_channels)


def _is_admin(user_id: int) -> bool:
    raw = os.getenv("ADMIN_IDS", "")
    return user_id in {int(x.strip()) for x in raw.split(",") if x.strip().isdigit()}


def _gate_markup(channels: list[dict]):
    kb = InlineKeyboardBuilder()
    _shown = _cap(channels)
    for ch in _shown:
        title = ch.get("channel_title") or ch["channel_username"]
        url = "https://t.me/" + ch["channel_username"].lstrip("@")
        kb.button(text=f"📢 {title}", url=url)
    _cap_note(kb, channels, _shown, what="ch")
    kb.button(text="✅ Я подписался — проверить", callback_data="gate:check")
    kb.adjust(1)
    return kb.as_markup()


def _gate_text(channels: list[dict]) -> str:
    lines = []
    _shown_t = _cap_text(channels)
    for ch in _shown_t:
        title = ch.get("channel_title") or ch["channel_username"]
        url = "https://t.me/" + ch["channel_username"].lstrip("@")
        lines.append(f'• <a href="{url}">{title}</a>')
    _cap_text_note(lines, channels, _shown_t, "каналов")
    body = "\n".join(lines)
    return (
        "👋 <b>Добро пожаловать!</b>\n\n"
        "Для использования бота необходимо подписаться на наши каналы:\n\n"
        f"{body}\n\n"
        "После подписки нажмите кнопку ниже ↓"
    )


async def _check_membership(bot, user_id: int, channels: list[dict]) -> list[dict]:
    """Returns list of channels user is NOT subscribed to."""
    not_subscribed = []
    for ch in channels:
        username = ch["channel_username"]
        try:
            member = await bot.get_chat_member(chat_id=username, user_id=user_id)
            if member.status in ("left", "kicked", "banned"):
                not_subscribed.append(ch)
        except Exception:
            # Fail-closed: if check fails (bot not in channel / API error), block user
            log.warning("subscription_gate: cannot check %s — blocking user %s", username, user_id)
            not_subscribed.append(ch)
    return not_subscribed


# Public API — for use by admin broadcast
async def check_membership(bot, user_id: int, channels: list[dict]) -> list[dict]:
    """Public wrapper: returns list of channels user is NOT subscribed to."""
    return await _check_membership(bot, user_id, channels)


def build_gate_text(channels: list[dict]) -> str:
    """Public wrapper: returns gate message text."""
    return _gate_text(channels)


def build_gate_markup(channels: list[dict]):
    """Public wrapper: returns gate InlineKeyboardMarkup."""
    return _gate_markup(channels)


class SubscriptionGateMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if not _gate_enabled or not _gate_channels:
            return await handler(event, data)

        if not isinstance(event, (Message, CallbackQuery)):
            return await handler(event, data)

        # Подтверждение оплаты пропускаем всегда: звёзды уже списаны, и гейт,
        # остановивший successful_payment, оставил бы человека без подписки,
        # за которую он заплатил.
        if isinstance(event, Message) and event.successful_payment:
            return await handler(event, data)

        # Права на свои данные (выгрузка и удаление, 152-ФЗ / GDPR) не зависят
        # от подписки на каналы: требовать подписку ради удаления — отказ в
        # праве, а не воронка.
        if isinstance(event, Message) and (event.text or "").split(maxsplit=1)[:1] in (
                ["/my_data"], ["/delete_my_data"]):
            return await handler(event, data)

        # Покупатель магазина (services/sales_shop) пришёл к продавцу, а не к
        # нам: подписка на наши каналы не может стоять между ним и заказом.
        if (isinstance(event, Message) and ((event.text or "").startswith("/start s-")
                                            or data.get("raw_state") == "ShopFSM:talk")) or (
                isinstance(event, CallbackQuery) and (event.data or "").startswith("sh:")):
            return await handler(event, data)

        user = event.from_user
        if not user:
            return await handler(event, data)

        if _is_admin(user.id):
            return await handler(event, data)

        bot = data.get("bot")
        if not bot:
            return await handler(event, data)

        # Гейт подписки — концепт ЛИЧНОГО чата с ботом. В группах/супергруппах/
        # каналах он не должен показываться ВООБЩЕ: там каждое сообщение любого
        # неподписанного участника рождало новый пост гейта прямо в чат. При
        # массовом инвайте (Мать-Дочка) это непрерывный спам приветствиями,
        # который выгонял только что приглашённых людей (подтверждено скринами
        # из прода). Кнопку «проверить» обрабатываем до этой отсечки — она
        # редактирует своё сообщение и безопасна где угодно, но новые гейты в
        # не-личных чатах не постим.
        chat = None
        if isinstance(event, Message):
            chat = event.chat
        elif isinstance(event, CallbackQuery) and event.message is not None:
            chat = event.message.chat

        # Handle "check" button — always re-verify against Telegram API, invalidate cache
        if isinstance(event, CallbackQuery) and event.data == "gate:check":
            _cache_invalidate(user.id)
            missing = await _check_membership(bot, user.id, _gate_channels)
            if not missing:
                _cache_set(user.id, True)
                await event.answer("✅ Подписка подтверждена!")
                try:
                    await event.message.edit_text(
                        "✅ <b>Спасибо за подписку!</b>\n\nНажмите /start, чтобы продолжить.",
                        parse_mode="HTML",
                    )
                except Exception:
                    log_exc_swallow(log, "edit success message after gate check")
            else:
                _cache_set(user.id, False)
                names = ", ".join(
                    ch.get("channel_title") or ch["channel_username"] for ch in missing
                )
                await event.answer(
                    f"Вы ещё не подписаны: {names}", show_alert=True
                )
            return None

        # Не личный чат — пропускаем без гейта. Именно здесь жил спам: гейт
        # постился в группу на каждое сообщение неподписанного участника.
        if chat is not None and getattr(chat, "type", None) != "private":
            return await handler(event, data)

        # Fast path: serve from cache (avoids Telegram API call per request)
        cached = _cache_get(user.id)
        if cached is True:
            return await handler(event, data)
        if cached is False:
            # Still blocked — show gate without API call
            text = _gate_text(_gate_channels)
            markup = _gate_markup(_gate_channels)
            if isinstance(event, Message):
                await event.answer(text, reply_markup=markup, parse_mode="HTML")
            elif isinstance(event, CallbackQuery):
                try:
                    await event.answer("Необходима подписка на каналы!", show_alert=True)
                except Exception:
                    log_exc_swallow(log, "answer subscription required alert")
                try:
                    await event.message.edit_text(text, reply_markup=markup, parse_mode="HTML")
                except Exception:
                    log_exc_swallow(log, "edit message to show gate")
            return None

        # Cache miss — check Telegram API, then cache the result
        missing = await _check_membership(bot, user.id, _gate_channels)
        _cache_set(user.id, len(missing) == 0)
        if not missing:
            return await handler(event, data)

        # Block — show gate screen
        text = _gate_text(_gate_channels)
        markup = _gate_markup(_gate_channels)

        if isinstance(event, Message):
            await event.answer(text, reply_markup=markup, parse_mode="HTML")
        elif isinstance(event, CallbackQuery):
            try:
                await event.answer("Необходима подписка на каналы!", show_alert=True)
            except Exception:
                log_exc_swallow(log, "answer subscription required alert")
            try:
                await event.message.edit_text(text, reply_markup=markup, parse_mode="HTML")
            except Exception:
                log_exc_swallow(log, "edit message to show gate")
                try:
                    await event.message.answer(text, reply_markup=markup, parse_mode="HTML")
                except Exception:
                    log_exc_swallow(log, "fallback send gate message")

        return None
