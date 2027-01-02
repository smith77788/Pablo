"""Виртуальный администратор без подключённого аккаунта: канал ведёт сам бот.

Владелец добавляет бота администратором канала (Telegram сам показывает список
его каналов), и этого хватает: публикует бот, а посты и просмотры открытого
канала читаются с его публичной страницы. Аккаунт, если он подключён и допущен к
публикации, остаётся первым выбором; бот — когда аккаунта нет или он на паузе.

Права проверяются дважды: событие о назначении приходит от Telegram, а перед
каждой публикацией мы убеждаемся, что владелец всё ещё администратор канала.
Человек, которого сняли с канала, не может вести его через нас.
"""
from __future__ import annotations

import logging
from typing import Optional

log = logging.getLogger(__name__)

_CHAT_BASE = 10 ** 12


def chat_id_of(channel_id: int) -> int:
    """managed_channels.channel_id → id чата в Bot API (-100…). ЧИСТАЯ."""
    return -(_CHAT_BASE + int(channel_id))


def channel_id_of(chat_id: int) -> int:
    return -int(chat_id) - _CHAT_BASE


def add_url(bot_username: str) -> str:
    """Ссылка, по которой Telegram предложит выбрать канал и выдать право публиковать."""
    return f"https://t.me/{bot_username}?startchannel=va&admin=post_messages"


# ── Доступ ─────────────────────────────────────────────────────────────────


async def connect(pool, owner_id: int, chat_id: int, title: str, username: str) -> int:
    """Бота сделали администратором с правом публиковать. → channel_id."""
    channel_id = channel_id_of(chat_id)
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute(
            "INSERT INTO va_bot_channels(owner_id, channel_id) VALUES($1,$2) "
            "ON CONFLICT (owner_id, channel_id) DO UPDATE SET can_post=TRUE, updated_at=now(), "
            # Бота сняли и добавили снова — о канале снова есть что рассказать.
            "announced_at=CASE WHEN va_bot_channels.can_post THEN va_bot_channels.announced_at END",
            int(owner_id), channel_id)
        # acc_id=0 — «аккаунта нет»: операции аккаунтов такой канал не берут, а
        # импорт из аккаунта позже допишет настоящий.
        await conn.execute(
            "INSERT INTO managed_channels(owner_id, acc_id, channel_id, title, username, type) "
            "VALUES($1,0,$2,$3,$4,'channel') ON CONFLICT (owner_id, channel_id) DO UPDATE "
            "SET title=EXCLUDED.title, username=EXCLUDED.username",
            int(owner_id), channel_id, title or "", username or "")
    return channel_id


async def mark_announced(pool, owner_id: int, channel_id: int) -> None:
    """Сообщение «бот добавлен в канал» дошло до владельца."""
    await pool.execute(
        "UPDATE va_bot_channels SET announced_at=now() WHERE owner_id=$1 AND channel_id=$2",
        int(owner_id), int(channel_id))


async def unannounced(pool, owner_id: int, limit: int = 3) -> list[dict]:
    """Каналы, где бот уже может публиковать, а владелец об этом не узнал.

    Так бывает, когда бота добавили в канал до первого /start: Telegram не даёт
    боту написать первым. /start показывает их кнопки «Веди канал сам»."""
    rows = await pool.fetch(
        "SELECT b.channel_id, COALESCE(m.title, '') AS title, COALESCE(m.username, '') AS username "
        "FROM va_bot_channels b "
        "LEFT JOIN managed_channels m ON m.owner_id=b.owner_id AND m.channel_id=b.channel_id "
        "WHERE b.owner_id=$1 AND b.can_post AND b.announced_at IS NULL "
        "ORDER BY b.updated_at DESC LIMIT $2", int(owner_id), int(limit))
    return [dict(r) for r in rows]


async def disconnect(pool, chat_id: int) -> None:
    """Бота сняли или лишили права публиковать."""
    await pool.execute(
        "UPDATE va_bot_channels SET can_post=FALSE, updated_at=now() WHERE channel_id=$1 AND can_post",
        channel_id_of(chat_id))


async def ready(pool, owner_id: int, channel_id: int) -> bool:
    """Публиковать ботом можно, только если база прямо это подтвердила."""
    return await pool.fetchval(
        "SELECT EXISTS(SELECT 1 FROM va_bot_channels WHERE owner_id=$1 AND channel_id=$2 AND can_post)",
        int(owner_id), int(channel_id)) is True


def own_topic_settings(current: Optional[dict]) -> dict:
    """Что дописать в настройки канала, чтобы он вёлся по своей теме. ЧИСТАЯ.

    «Веди канал сам» — просьба продолжать именно этот канал: его тему, тон и
    формат. Общая стратегия сети несёт чужой бизнес, ресурс и посты соседей, и
    канал с другой тематикой начинал писать о них (жалоба владельца 27.12.2026:
    добавил канал другой тематики — пошли посты про трафик и арбитраж). Поэтому
    канал без выбранной роли ведётся отдельно; роль, которую владелец выбрал
    сам, не трогаем — включить канал в сеть можно в его настройках.
    """
    from services import channel_admin as ca

    return ca.with_own_topic({}, current)


async def lead(pool, owner_id: int, channel_id: int) -> None:
    """Поставить администратора на канал. Уже настроенный только включается."""
    from services import channel_admin as ca
    from services import trial

    if await ready(pool, owner_id, channel_id):
        await trial.maybe_grant(pool, owner_id, channel_id=channel_id)
    current = await ca.get_admin(pool, owner_id, channel_id)
    own = own_topic_settings(current)
    if not current:
        await ca.install(pool, owner_id, int(channel_id), own)
        return
    changes = dict(own)
    if not current["enabled"]:
        changes["enabled"] = True
    if changes:
        await ca.save_settings(pool, owner_id, int(channel_id), changes)
    if own:
        # План мог уже держать взаимопиар соседей по сети: собираем его заново.
        await ca.skip_planned(pool, owner_id, int(channel_id))


# ── Чтение канала ──────────────────────────────────────────────────────────


async def snapshot(pool, owner_id: int, channel_id: int, *, msg_ids: Optional[list[int]] = None,
                   recent_limit: int = 20, bot=None) -> Optional[dict]:
    """Снимок в том же виде, что и через аккаунт. None — бот канал не видит.

    У закрытого канала публичной страницы нет: Bot API отдаёт название, описание
    и число подписчиков, а прошлые посты и просмотры — нет.
    """
    if not await ready(pool, owner_id, channel_id):
        return None
    if bot is None:
        from aiogram import Bot

        from config import BOT_TOKEN
        async with Bot(BOT_TOKEN) as own:
            return await _snapshot(own, channel_id, msg_ids, recent_limit)
    return await _snapshot(bot, channel_id, msg_ids, recent_limit)


async def _snapshot(bot, channel_id: int, msg_ids, recent_limit: int) -> Optional[dict]:
    from services import channel_checkup as cc

    try:
        chat = await bot.get_chat(chat_id_of(channel_id))
        members = await bot.get_chat_member_count(chat_id_of(channel_id))
    except Exception:
        log.info("va_bot_door: канал %s не прочитан", channel_id, exc_info=True)
        return None
    posts: list[dict] = []
    if chat.username:
        try:
            posts = (await cc.read(chat.username))["recent"]
        except cc.CheckupError:
            log.info("va_bot_door: публичная страница @%s не прочитана", chat.username)
    # Пересылки и реакции страница не показывает: честные нули, а не догадка.
    rows = [{**p, "forwards": 0, "reactions": 0} for p in posts]
    wanted = {int(i) for i in msg_ids or []}
    return {
        "title": chat.title or "", "username": chat.username or "",
        "about": getattr(chat, "description", "") or "", "members_count": int(members or 0),
        "recent": rows[:recent_limit],
        "by_id": {p["id"]: {k: p[k] for k in ("views", "forwards", "reactions")}
                  for p in rows if p["id"] in wanted},
    }
