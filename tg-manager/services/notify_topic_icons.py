"""Значки тем уведомлений из списка Telegram.

ЗАЧЕМ. Владелец (27.12.2026) хочет у тем бота значки, а не цветные кружки.
Свои (премиум) эмодзи значком темы бот поставить не может: Telegram пускает
только значки из getForumTopicIconStickers, даже если у владельца бота
Premium (ответ разработчиков Bot API, tdlib/telegram-bot-api#943). Поэтому
берём из этого списка ближайший к эмодзи темы, а эмодзи из названия убираем,
чтобы он не стоял дважды. Своими значками из набора Infragram владелец может
заменить их сам в Telegram.

Нет значка (список не пришёл, близкого нет) — тема остаётся как была:
цветной кружок и эмодзи в названии.
"""
from __future__ import annotations

import logging
import time

from services import community_templates as ct

log = logging.getLogger(__name__)

_CACHE: dict[str, object] = {"icons": None, "at": 0.0}
_TTL_S = 6 * 3600.0


def lead_emoji(name: str) -> str:
    """Эмодзи в начале названия темы (без VS16) или пусто. ЧИСТАЯ."""
    head = (name or "").split(" ", 1)[0]
    return head.replace("\ufe0f", "") if head and not head[0].isalnum() else ""


def bare_name(name: str) -> str:
    """Название без начального эмодзи — его заменяет значок. ЧИСТАЯ."""
    return name.split(" ", 1)[1] if lead_emoji(name) and " " in name else name


def _entry(st) -> tuple[str, str]:
    if isinstance(st, dict):
        return st.get("emoji") or "", st.get("custom_emoji_id") or ""
    return getattr(st, "emoji", "") or "", getattr(st, "custom_emoji_id", "") or ""


async def _icons(bot) -> dict[str, str]:
    fresh = time.monotonic() - float(_CACHE["at"] or 0.0) < _TTL_S
    if _CACHE["icons"] is not None and fresh:
        return _CACHE["icons"]  # type: ignore[return-value]
    get = getattr(bot, "get_forum_topic_icon_stickers", None)
    if get is None:
        return {}
    icons: dict[str, str] = {}
    try:
        for st in await get() or []:
            e, cid = _entry(st)
            if e and cid:
                icons.setdefault(e.replace("\ufe0f", ""), cid)
    except Exception:
        log.debug("notify_topic_icons: список значков не получен", exc_info=True)
    _CACHE["icons"] = icons
    _CACHE["at"] = time.monotonic()
    return icons


async def icon_for(bot, name: str) -> str:
    """custom_emoji_id значка Telegram для темы с таким названием или пусто."""
    emoji = lead_emoji(name)
    if not emoji:
        return ""
    icons = await _icons(bot)
    for cand in ct.topic_icon_candidates(emoji):
        if cand in icons:
            return icons[cand]
    return ""
