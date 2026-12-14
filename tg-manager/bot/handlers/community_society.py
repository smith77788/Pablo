"""Community Builder в группе: команды участников и учёт активности.

Работает только в группах, привязанных к Community Builder (`cb_communities`);
в остальных чатах обработчики поднимают SkipHandler, и апдейт идёт дальше.

Команды участников:
  /help — список команд;  /me — профиль в каталоге специалистов;
  /find — каталог специалистов и компаний;  /top — рейтинг репутации;
  /offer /request /job /cv /project /partner — публикация на проверку модератору;
  /rep — благодарность участнику (ответом на его сообщение);  /kb — база знаний.

Учёт активности (кто вступил, кто пишет, в каких разделах) — outer-middleware
`CommunityActivityMiddleware`: он видит каждое сообщение раньше остальных
роутеров, ничего не меняет и никогда не роняет обработку.
"""
from __future__ import annotations

import html
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

import asyncpg
from aiogram import BaseMiddleware, Bot, F, Router
from aiogram.dispatcher.event.bases import SkipHandler
from aiogram.filters import Command, CommandObject
from aiogram.filters.callback_data import CallbackData
from aiogram.types import CallbackQuery, LinkPreviewOptions, Message, TelegramObject
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.utils.owner_error import owner_error
from services import community_builder as cb
from services import community_society as soc

log = logging.getLogger(__name__)
router = Router()

_GROUP = {"group", "supergroup"}


class CbListingCb(CallbackData, prefix="cbls"):
    action: str        # ok | no
    lid: int
    cid: int


class CbIntroCb(CallbackData, prefix="cbin"):
    """Ответ адресата на запрос знакомства. Строку с теми же полями собирает
    `community_builder.intro_callback` — запрос шлёт воркер, а не aiogram."""
    action: str        # ok | no
    iid: int
    cid: int


# ── Кэш «чат → сообщество» ───────────────────────────────────────────────────
# Middleware смотрит каждое групповое сообщение всех групп бота; ходить в базу
# на каждое — дорого. Короткий кэш на минуту; пропуск сообщества на минуту
# после привязки — цена, которую видно только в счётчиках активности.
_CACHE: dict[int, tuple[float, dict[str, Any] | None]] = {}
_CACHE_TTL = 60.0


async def _community(pool: asyncpg.Pool, chat_id: int) -> dict[str, Any] | None:
    now = time.monotonic()
    hit = _CACHE.get(chat_id)
    if hit and now - hit[0] < _CACHE_TTL:
        return hit[1]
    try:
        com = await cb.community_by_chat(pool, chat_id)
    except Exception:  # noqa: BLE001 - нет базы — нет сообщества, обработка идёт дальше
        log.debug("community_by_chat failed chat=%s", chat_id, exc_info=True)
        return hit[1] if hit else None
    if com:
        # Разделы, где владелец разрешил собирать знания, — в тот же кэш:
        # middleware спрашивает их на каждом сообщении.
        try:
            from services import community_brain
            com["_brain_threads"] = await community_brain.brain_threads(pool, com["id"], com.get("ai_settings"))
        except Exception:  # noqa: BLE001 — без списка просто ничего не сохраняем
            com["_brain_threads"] = set()
    if len(_CACHE) > 5000:
        _CACHE.clear()
    _CACHE[chat_id] = (now, com)
    return com


def _name(u) -> str:
    return " ".join(x for x in (u.first_name, u.last_name) if x)[:128] if u else ""


class CommunityActivityMiddleware(BaseMiddleware):
    """Учёт живых участников и активности разделов. Только чтение апдейта."""

    async def __call__(self, handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
                       event: TelegramObject, data: dict[str, Any]) -> Any:
        try:
            if isinstance(event, Message) and event.chat and event.chat.type in _GROUP:
                pool = data.get("pool")
                if pool is not None:
                    await self._record(pool, event)
        except Exception:  # noqa: BLE001 - учёт не должен мешать обработке
            log.debug("community activity", exc_info=True)
        return await handler(event, data)

    @staticmethod
    async def _record(pool: asyncpg.Pool, m: Message) -> None:
        com = await _community(pool, m.chat.id)
        if not com:
            return
        cid = com["id"]
        thread = m.message_thread_id if m.is_topic_message else None
        if m.new_chat_members:
            n = 0
            for u in m.new_chat_members:
                if u.is_bot:
                    continue
                await soc.touch_member(pool, cid, u.id, username=u.username or "", full_name=_name(u),
                                       joined=True)
                n += 1
            if n:
                await soc.record_activity(pool, cid, None, joins=n)
            return
        if m.left_chat_member:
            u = m.left_chat_member
            if not u.is_bot:
                await soc.touch_member(pool, cid, u.id, username=u.username or "", full_name=_name(u),
                                       left=True)
                await soc.record_activity(pool, cid, None, leaves=1)
            return
        u = m.from_user
        if not u or u.is_bot:
            return
        await soc.touch_member(pool, cid, u.id, username=u.username or "", full_name=_name(u), message=True)
        await soc.record_activity(pool, cid, thread, messages=1)
        # Коллективный разум: только разделы, отмеченные владельцем.
        if int(thread or 0) in (com.get("_brain_threads") or set()) and (m.text or m.caption):
            from services import community_brain
            await community_brain.capture(
                pool, cid, thread_id=thread, message_id=m.message_id, author_tg=u.id, author_name=_name(u),
                text=m.text or m.caption or "",
                reply_to=m.reply_to_message.message_id if m.reply_to_message else None)


# ── Команды ──────────────────────────────────────────────────────────────────

HELP = (
    "<b>Команды сообщества</b>\n\n"
    "/me — ваш профиль в каталоге специалистов\n"
    "/find &lt;запрос&gt; — найти специалиста или компанию\n"
    "/top — рейтинг деловой репутации\n"
    "/offer — опубликовать предложение (первая строка — заголовок)\n"
    "/request — опубликовать запрос\n"
    "/job — вакансия, /cv — резюме\n"
    "/project — совместный проект, /partner — партнёрство\n"
    "/rep — поблагодарить участника (ответом на его сообщение)\n"
    "/kb &lt;запрос&gt; — поиск по базе знаний\n"
    "/ask &lt;вопрос&gt; — ответ по базе знаний и обсуждениям, со ссылками на источники\n"
    "/match — кого вам стоит знать: по вашим «Ищу» и «Предлагаю»\n"
    "/intro &lt;причина&gt; — попросить знакомства (ответом на сообщение участника)\n\n"
    "Публикации проверяет модератор и выкладывает в профильный раздел."
)

PROFILE_HINT = (
    "Заполнить профиль — одной командой:\n"
    "<code>/me Специализация: закупка трафика\n"
    "Компания: Название\n"
    "О себе: коротко о проектах\n"
    "Ищу: партнёров по ботам\n"
    "Интересы: трафик, боты, сетки\n"
    "Предлагаю: настройка ботов, аудит рекламы\n"
    "Знакомства: да\n"
    "Видимость: участники</code>\n\n"
    "«Знакомства: да» — другие участники смогут попросить знакомства, "
    "контакт откроется только после вашего согласия. "
    "Видимость: все / участники / администрация.\n\n"
    "Или коротко: <code>/me специализация; компания; о себе; что ищу</code>"
)


async def _need(message: Message, pool: asyncpg.Pool) -> dict[str, Any]:
    if not message.chat or message.chat.type not in _GROUP:
        raise SkipHandler
    com = await _community(pool, message.chat.id)
    if not com:
        raise SkipHandler
    return com


def _member_line(m: dict[str, Any]) -> str:
    who = html.escape(m.get("full_name") or "") or "участник"
    if m.get("username"):
        who += f" (@{html.escape(m['username'])})"
    badges = ("✅" if m.get("verified") else "") + (" ⭐" if m.get("role") == "expert" else "")
    what = ", ".join(html.escape(x) for x in (m.get("specialization"), m.get("company")) if x)
    rep = int(m.get("reputation") or 0)
    return f"• {who} {badges}".rstrip() + (f" — {what}" if what else "") + (f" · репутация {rep}" if rep else "")


@router.message(Command("help"), F.chat.type.in_(_GROUP))
async def cmd_help(message: Message, pool: asyncpg.Pool) -> None:
    await _need(message, pool)
    await message.reply(HELP)


@router.message(Command("me"), F.chat.type.in_(_GROUP))
async def cmd_me(message: Message, command: CommandObject, pool: asyncpg.Pool) -> None:
    com = await _need(message, pool)
    u = message.from_user
    if not u:
        return
    if not (command.args or "").strip():
        row = await pool.fetchrow("SELECT * FROM cb_members WHERE community_id=$1 AND tg_user_id=$2",
                                  com["id"], u.id)
        if row and (row["specialization"] or row["company"] or row["about"]):
            m = dict(row)
            text = ("<b>Ваш профиль</b>\n" + _member_line(m)
                    + (f"\nО себе: {html.escape(m['about'])}" if m["about"] else "")
                    + (f"\nИщу: {html.escape(m['looking_for'])}" if m["looking_for"] else "")
                    + (f"\nИнтересы: {html.escape(', '.join(m['interests']))}" if m["interests"] else "")
                    + "\n\n" + PROFILE_HINT)
        else:
            text = "Профиль ещё не заполнен.\n\n" + PROFILE_HINT
        await message.reply(text)
        return
    fields = soc.parse_profile_text(command.args or "")
    if not fields:
        await message.reply("Не понял формат.\n\n" + PROFILE_HINT)
        return
    m = await soc.update_profile(pool, com["id"], u.id, fields, username=u.username or "", full_name=_name(u))
    await message.reply("✅ Профиль сохранён — вас найдут через /find.\n" + _member_line(m))


@router.message(Command("find"), F.chat.type.in_(_GROUP))
async def cmd_find(message: Message, command: CommandObject, pool: asyncpg.Pool) -> None:
    com = await _need(message, pool)
    q = (command.args or "").strip()
    if not q:
        await message.reply("Напишите, кого ищете: <code>/find трафик</code>, <code>/find разработчик ботов</code>")
        return
    people = await soc.find_specialists(pool, com["id"], q)
    companies = await soc.list_companies(pool, com["id"], q)
    if not people and not companies:
        await message.reply(f"По запросу «{html.escape(q[:60])}» пока никого. Заполните свой профиль — /me.")
        return
    lines = [f"🔍 <b>{html.escape(q[:60])}</b>"]
    if people:
        lines += ["", "Специалисты:"] + [_member_line(m) for m in people]
    if companies:
        lines += ["", "Компании и сервисы:"] + [
            f"• {html.escape(c['name'])}{' ✅' if c['verified'] else ''}"
            + (f" — {html.escape(c['category'])}" if c["category"] else "") for c in companies[:6]]
    await message.reply("\n".join(lines))


@router.message(Command("top"), F.chat.type.in_(_GROUP))
async def cmd_top(message: Message, pool: asyncpg.Pool) -> None:
    com = await _need(message, pool)
    res = await soc.list_members(pool, com["id"], sort="reputation", limit=10)
    rows = [m for m in res["items"] if int(m.get("reputation") or 0) > 0]
    if not rows:
        await message.reply("Рейтинг пока пуст. Поблагодарите участника — ответьте на его сообщение командой /rep.")
        return
    await message.reply("🏆 <b>Деловая репутация</b>\n" + "\n".join(_member_line(m) for m in rows))


@router.message(Command("rep"), F.chat.type.in_(_GROUP))
async def cmd_rep(message: Message, command: CommandObject, pool: asyncpg.Pool) -> None:
    com = await _need(message, pool)
    target = message.reply_to_message.from_user if message.reply_to_message else None
    if not target or target.is_bot or not message.from_user:
        await message.reply("Ответьте командой /rep на сообщение участника, которого хотите поблагодарить.")
        return
    await soc.touch_member(pool, com["id"], target.id, username=target.username or "", full_name=_name(target))
    res = await soc.give_rep(pool, com["id"], message.from_user.id, target.id, command.args or "")
    if res["ok"]:
        await message.reply(f"🤝 Спасибо отмечено. Репутация {html.escape(_name(target))}: {res['reputation']}")
    else:
        await message.reply(html.escape(res["reason"]))


@router.message(Command("ask"), F.chat.type.in_(_GROUP))
async def cmd_ask(message: Message, command: CommandObject, pool: asyncpg.Pool) -> None:
    """Ответ коллективного разума: только по базе знаний и сохранённым
    обсуждениям, с номерами источников. Нет в источниках — так и говорим."""
    com = await _need(message, pool)
    q = (command.args or "").strip()
    if len(q) < 5:
        await message.reply("Напишите вопрос после команды: <code>/ask как прогревать аккаунты под рекламу</code>")
        return
    from services import community_brain
    res = await community_brain.answer(pool, com, q)
    if not res["found"]:
        await message.reply("В базе знаний и обсуждениях ответа пока нет. Задайте вопрос в профильном разделе — "
                            "удачный ответ куратор сохранит в базу.")
        return
    lines = []
    for i, s in enumerate(res["sources"][:6], 1):
        title = html.escape(s["title"][:80])
        lines.append(f"[{i}] " + (f'<a href="{html.escape(s["link"])}">{title}</a>' if s.get("link") else title))
    body = html.escape(res["answer"]) if res.get("answer") else "Нашлось по теме:"
    await message.reply(f"🧠 {body}\n\n<b>Источники</b>\n" + "\n".join(lines),
                        link_preview_options=LinkPreviewOptions(is_disabled=True))


@router.message(Command("match"), F.chat.type.in_(_GROUP))
async def cmd_match(message: Message, pool: asyncpg.Pool) -> None:
    """Подбор из графа: для ваших потребностей — кто может помочь, и чьим
    потребностям подходите вы. Показываются только открытые к знакомствам."""
    com = await _need(message, pool)
    u = message.from_user
    if not u:
        return
    from services import community_opportunities as opp
    rows = await opp.match_needs(pool, com["id"], viewer="member", limit=300)
    mine = [r for r in rows if r["seeker_id"] == u.id][:5]
    for_me = [r for r in rows if r["candidate_id"] == u.id][:5]
    if not mine and not for_me:
        await message.reply("Пока совпадений нет. Заполните в /me строки «Ищу» и «Предлагаю» — "
                            "подбор идёт по ним и по специализации участников.")
        return
    parts = []
    if mine:
        parts.append("<b>Могут помочь вам</b>\n" + "\n".join(
            f"• {html.escape(r['candidate'])} — {html.escape(r['why'])}" for r in mine))
    if for_me:
        parts.append("<b>Ваш опыт нужен</b>\n" + "\n".join(
            f"• {html.escape(r['seeker'] or 'участнику')}: «{html.escape(r['need'])}»" for r in for_me))
    parts.append("Познакомиться — ответьте на сообщение участника командой /intro и коротко напишите зачем.")
    await message.reply("\n\n".join(parts))


@router.message(Command("intro"), F.chat.type.in_(_GROUP))
async def cmd_intro(message: Message, command: CommandObject, pool: asyncpg.Pool) -> None:
    com = await _need(message, pool)
    target = message.reply_to_message.from_user if message.reply_to_message else None
    if not target or target.is_bot or not message.from_user:
        await message.reply("Ответьте командой /intro на сообщение участника и коротко напишите причину.")
        return
    from services import community_opportunities as opp
    from services import operation_bus
    await soc.touch_member(pool, com["id"], message.from_user.id, username=message.from_user.username or "",
                           full_name=_name(message.from_user))
    try:
        intro = await opp.create_intro(pool, com["id"], from_tg=message.from_user.id, to_tg=target.id,
                                       reason=command.args or "", origin="member")
    except ValueError as e:
        await message.reply(owner_error(e))
        return
    try:
        await operation_bus.submit(pool, com["owner_id"], "community_publish",
                                   {"community_id": com["id"], "target": "intro", "id": intro["id"]}, total_items=1)
    except PermissionError:
        await pool.execute("UPDATE cb_intros SET status='undeliverable', decided_at=now() WHERE id=$1", intro["id"])
        await message.reply("Знакомства в этом сообществе сейчас недоступны — тариф владельца их не включает.")
        return
    await message.reply("📨 Запрос знакомства отправлен в личные сообщения. "
                        "Контакт откроется, только если участник согласится.")


@router.message(Command("kb"), F.chat.type.in_(_GROUP))
async def cmd_kb(message: Message, command: CommandObject, pool: asyncpg.Pool) -> None:
    com = await _need(message, pool)
    q = (command.args or "").strip()
    if not q:
        await message.reply("Напишите, что найти: <code>/kb лимиты</code>")
        return
    arts = [a for a in await soc.kb_list(pool, com["id"], q=q) if a["status"] == "active"][:4]
    if not arts:
        await message.reply(f"В базе знаний по «{html.escape(q[:60])}» ничего нет. Предложите материал администрации.")
        return
    parts = []
    for a in arts:
        body = a["body"][:350] + ("…" if len(a["body"]) > 350 else "")
        parts.append(f"🧠 <b>{html.escape(a['title'])}</b>\n{html.escape(body)}")
    await message.reply("\n\n".join(parts))


_LISTING_CMDS = {"offer": "offer", "request": "request", "job": "job", "cv": "job",
                 "project": "project", "partner": "partnership"}


@router.message(Command(*_LISTING_CMDS.keys()), F.chat.type.in_(_GROUP))
async def cmd_listing(message: Message, command: CommandObject, bot: Bot, pool: asyncpg.Pool) -> None:
    com = await _need(message, pool)
    u = message.from_user
    if not u:
        return
    cmd = (command.command or "").lower()
    kind = _LISTING_CMDS.get(cmd, "offer")
    title, body = soc.parse_listing(command.args or "")
    if not title:
        await message.reply(f"Напишите после /{cmd} заголовок первой строкой, а детали — со следующей строки. "
                            "Шаблон — в закреплённом сообщении раздела.")
        return
    if cmd == "cv":
        title = "Резюме: " + title
    try:
        lst = await soc.create_listing(pool, com["id"], kind, title=title, body=body, author_user_id=u.id,
                                       author_name=_name(u) + (f" (@{u.username})" if u.username else ""))
    except ValueError as e:
        await message.reply(owner_error(e))
        return
    await message.reply("📝 Принято на проверку модератору. После одобрения публикация появится в профильном разделе.")
    # Владельцу — карточка с решением в один тап.
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Опубликовать", callback_data=CbListingCb(action="ok", lid=lst["id"], cid=com["id"]))
    kb.button(text="❌ Отклонить", callback_data=CbListingCb(action="no", lid=lst["id"], cid=com["id"]))
    try:
        await bot.send_message(
            com["owner_id"],
            f"🛒 Новая публикация на проверке в «{html.escape(com['title'])}»\n\n"
            f"{html.escape(soc.listing_text(lst))}",
            reply_markup=kb.as_markup())
    except Exception:  # noqa: BLE001 - владелец мог не запускать бота; публикация ждёт в Mini App
        log.debug("listing notify owner failed", exc_info=True)


async def approve_listing(pool: asyncpg.Pool, community: dict[str, Any], listing_id: int,
                          actor: str = "owner") -> int | None:
    """Одобрить и поставить публикацию в очередь. Общая дверь для бота и мини-аппа."""
    from services import operation_bus
    row = await soc.moderate_listing(pool, community["id"], listing_id, "approve", actor=actor)
    if not row:
        return None
    return await operation_bus.submit(pool, community["owner_id"], "community_publish",
                                      {"community_id": community["id"], "target": "listing",
                                       "id": listing_id}, total_items=1)


@router.callback_query(CbListingCb.filter())
async def cb_listing(callback: CallbackQuery, callback_data: CbListingCb, pool: asyncpg.Pool) -> None:
    com = await cb.get_community(pool, callback.from_user.id, callback_data.cid)
    if not com:
        await callback.answer("Решение может принять только владелец сообщества", show_alert=True)
        return
    if callback_data.action == "ok":
        op = await approve_listing(pool, com, callback_data.lid, actor=f"владелец {callback.from_user.id}")
        note = "✅ Одобрено — публикуется" if op else "Уже обработано"
    else:
        row = await soc.moderate_listing(pool, com["id"], callback_data.lid, "reject",
                                         actor=f"владелец {callback.from_user.id}")
        note = "❌ Отклонено" if row else "Уже обработано"
    await callback.answer(note)
    try:
        if callback.message:
            await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:  # noqa: BLE001
        pass


@router.callback_query(CbIntroCb.filter())
async def cb_intro(callback: CallbackQuery, callback_data: CbIntroCb, bot: Bot, pool: asyncpg.Pool) -> None:
    """Решает адресат. Принято — обоим приходят контакты друг друга."""
    from services import community_opportunities as opp
    row = await opp.decide_intro(pool, callback_data.cid, callback_data.iid, by_tg=callback.from_user.id,
                                 accept=callback_data.action == "ok")
    if not row:
        await callback.answer("Запрос уже закрыт или адресован не вам", show_alert=True)
        return
    try:
        if callback.message:
            await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:  # noqa: BLE001 — кнопки просто останутся, решение уже записано
        pass
    if row["status"] != "accepted":
        await callback.answer("Отклонено")
        return
    await callback.answer("Принято")
    # Дальше — только из строки, которую адресат сам закрыл своим решением,
    # а не из кнопки: решение проверено по его id.
    community_id = int(row["community_id"])

    async def _card(tg_id: int) -> str:
        m = await pool.fetchrow("SELECT full_name, username, specialization FROM cb_members "
                                "WHERE community_id=$1 AND tg_user_id=$2", community_id, tg_id)
        name = html.escape((m and m["full_name"]) or "участник")
        link = f"@{html.escape(m['username'])}" if m and m["username"] else f'<a href="tg://user?id={int(tg_id)}">написать</a>'
        spec = f" — {html.escape(m['specialization'])}" if m and m["specialization"] else ""
        return f"{name}{spec}: {link}"

    for to, other in ((row["from_tg"], row["to_tg"]), (row["to_tg"], row["from_tg"])):
        try:
            await bot.send_message(to, "🤝 Знакомство состоялось.\n" + await _card(other)
                                   + "\n\nПо итогу сотрудничества администрация может отметить результат.")
        except Exception:  # noqa: BLE001 — человек мог закрыть ЛС с ботом; согласие уже записано
            log.info("community intro %s: не доставлено %s", callback_data.iid, to)
