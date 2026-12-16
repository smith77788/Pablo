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


class CbOrderCb(CallbackData, prefix="cbo"):
    """Кнопка стороны заказа. Строку собирает `community_exchange.order_callback`.
    Сообщества в кнопке нет: заказ и роль нажавшего берутся из базы."""
    action: str
    oid: int


class CbReviewCb(CallbackData, prefix="cbrv"):
    """Оценка второй стороне после завершения заказа."""
    oid: int
    stars: int


class CbVentureAppCb(CallbackData, prefix="cbva"):
    """Решение автора проекта по заявке в команду. Строку собирает
    `community_ventures.app_callback`; права — по id нажавшего."""
    action: str        # ok | no
    aid: int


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
    "/intro &lt;причина&gt; — попросить знакомства (ответом на сообщение участника)\n"
    "/order &lt;задача&gt; — заказать (ответом на предложение или сообщение участника)\n"
    "/orders — ваши заказы и их статусы\n"
    "/review &lt;номер&gt; &lt;текст&gt; — дописать отзыв к завершённому заказу\n"
    "/trust — профиль доверия: что подтверждено, что заявлено, что из истории\n"
    "/venture — завести проект и набрать команду, /ventures — проекты и открытые роли\n"
    "/join &lt;номер&gt; &lt;роль&gt; — подать заявку в команду проекта\n\n"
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
        body, price, category = soc.listing_meta(body)
        lst = await soc.create_listing(pool, com["id"], kind, title=title, body=body, author_user_id=u.id,
                                       author_name=_name(u) + (f" (@{u.username})" if u.username else ""),
                                       price=price, category=category)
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


# ── Биржа: заказы, отзывы, доверие ──────────────────────────────────────────

async def _send_order_notice(bot: Bot, pool: asyncpg.Pool, event_id: int, *, skip_tg: int | None = None) -> int:
    """Карточка заказа обеим сторонам (кроме нажавшего — ему правится его
    сообщение). Событие занимается до отправки: повтор не шлёт второй раз."""
    from aiogram.types import InlineKeyboardMarkup
    from services import community_exchange as ex
    got = await ex.pending_notices(pool, event_id)
    if not got:
        return 0
    order, note = got["order"], ex.notice_note(got["event"])
    sent = 0
    for role, to in (("buyer", order["buyer_tg"]), ("seller", order["seller_tg"])):
        if skip_tg is not None and int(to) == int(skip_tg):
            continue
        markup = ex.markup_for(order, role)
        try:
            await bot.send_message(int(to), html.escape(ex.order_text(order, role, event_note=note)),
                                   reply_markup=InlineKeyboardMarkup.model_validate(markup) if markup else None)
            sent += 1
        except Exception:  # noqa: BLE001 — человек мог не запускать бота; заказ виден в /orders
            log.info("community order %s: уведомление не доставлено %s", order["id"], to)
    return sent


@router.message(Command("order"), F.chat.type.in_(_GROUP))
async def cmd_order(message: Message, command: CommandObject, bot: Bot, pool: asyncpg.Pool) -> None:
    from services import community_exchange as ex
    com = await _need(message, pool)
    u = message.from_user
    reply = message.reply_to_message
    if not u or not reply:
        await message.reply("Ответьте командой /order на опубликованное предложение (или на сообщение "
                            "участника) и коротко опишите задачу.")
        return
    details = (command.args or "").strip()
    listing_id = await pool.fetchval(
        "SELECT id FROM cb_listings WHERE community_id=$1 AND tg_message_id=$2 AND status='published'",
        com["id"], reply.message_id)
    seller = None
    title = ""
    if not listing_id:
        target = reply.from_user
        if not target or target.is_bot:
            await message.reply("Это сообщение не опубликованное предложение и не сообщение участника.")
            return
        if not details:
            await message.reply("Опишите задачу после /order — это и будет заказ.")
            return
        seller, title = target.id, details.splitlines()[0][:200]
    await soc.touch_member(pool, com["id"], u.id, username=u.username or "", full_name=_name(u))
    try:
        price = None
        for line in details.splitlines():
            if line.strip().lower().startswith("цена:"):
                price = line.split(":", 1)[1]
        order = await ex.create_order(pool, com["id"], buyer_tg=u.id, listing_id=listing_id, seller_tg=seller,
                                      title=title, details=details, price=price)
    except ValueError as e:
        await message.reply(owner_error(e))
        return
    sent = await _send_order_notice(bot, pool, order["event_id"], skip_tg=u.id)
    if sent:
        await message.reply(f"🔁 Заказ №{order['id']} отправлен исполнителю в личные сообщения. "
                            "Статус — командой /orders, ответ придёт сюда же, в личку от бота.")
    else:
        await message.reply(f"🔁 Заказ №{order['id']} создан, но исполнитель не открывал бота — "
                            "сообщение до него не дошло. Попросите его написать боту и набрать /orders.")


@router.message(Command("orders"), F.chat.type.in_(_GROUP))
async def cmd_orders(message: Message, pool: asyncpg.Pool) -> None:
    from services import community_exchange as ex
    com = await _need(message, pool)
    if not message.from_user:
        return
    res = await ex.list_orders(pool, com["id"], tg_id=message.from_user.id, limit=10)
    if not res["items"]:
        await message.reply("У вас пока нет заказов. Заказать — ответом /order на опубликованное предложение.")
        return
    lines = [f"<b>Ваши заказы</b> (всего {res['total']}, показаны последние {len(res['items'])}):"]
    for o in res["items"]:
        side = "заказчик" if int(o["buyer_tg"]) == message.from_user.id else "исполнитель"
        lines.append(f"№{o['id']} · {html.escape(o['title'][:60])} — {o['status_label']} ({side})")
    lines.append("\nКнопки действий приходят в личные сообщения от бота.")
    await message.reply("\n".join(lines))


@router.message(Command("review"), F.chat.type.in_(_GROUP))
async def cmd_review(message: Message, command: CommandObject, pool: asyncpg.Pool) -> None:
    from services import community_exchange as ex
    await _need(message, pool)
    parts = (command.args or "").strip().split(maxsplit=1)
    if len(parts) < 2 or not parts[0].lstrip("№").isdigit() or not message.from_user:
        await message.reply("Напишите номер заказа и текст отзыва: <code>/review 12 Сделали быстро</code>")
        return
    try:
        await ex.add_review(pool, int(parts[0].lstrip("№")), author_tg=message.from_user.id, body=parts[1])
    except ValueError as e:
        await message.reply(owner_error(e))
        return
    await message.reply("📝 Отзыв дополнен.")


@router.message(Command("trust"), F.chat.type.in_(_GROUP))
async def cmd_trust(message: Message, pool: asyncpg.Pool) -> None:
    from services import community_trust as trust
    com = await _need(message, pool)
    target = message.reply_to_message.from_user if message.reply_to_message else message.from_user
    if not target or target.is_bot:
        await message.reply("Ответьте /trust на сообщение участника или наберите без ответа — для себя.")
        return
    p = await trust.profile(pool, com["id"], target.id, viewer="member")
    if not p:
        await message.reply("Этого участника ещё нет в каталоге сообщества.")
        return
    await message.reply(html.escape(trust.profile_text(p)))


@router.callback_query(CbOrderCb.filter())
async def cb_order(callback: CallbackQuery, callback_data: CbOrderCb, bot: Bot, pool: asyncpg.Pool) -> None:
    """Действие стороны заказа. Роль проверяет сам переход по id нажавшего."""
    from aiogram.types import InlineKeyboardMarkup
    from services import community_exchange as ex
    try:
        order = await ex.transition(pool, callback_data.oid, actor_tg=callback.from_user.id,
                                    action=callback_data.action)
    except ValueError as e:
        await callback.answer(owner_error(e, html_escape=False), show_alert=True)
        return
    await callback.answer(order["status_label"])
    role = order["actor_role"]
    markup = ex.markup_for(order, role)
    try:
        if callback.message:
            await callback.message.edit_text(
                html.escape(ex.order_text(order, role)),
                reply_markup=InlineKeyboardMarkup.model_validate(markup) if markup else None)
    except Exception:  # noqa: BLE001 — старое сообщение могло не редактироваться; переход записан
        pass
    await _send_order_notice(bot, pool, order["event_id"], skip_tg=callback.from_user.id)
    if order["status"] == "disputed":
        owner = await pool.fetchrow("SELECT owner_id, title FROM cb_communities WHERE id=$1",
                                    int(order["community_id"]))
        if owner:
            try:
                await bot.send_message(int(owner["owner_id"]),
                                       f"⚖️ Открыт спор по заказу №{order['id']} в «{html.escape(owner['title'])}». "
                                       "Решение — в мини-аппе: Конструктор сообществ → Биржа.")
            except Exception:  # noqa: BLE001 — спор виден на экране биржи
                log.debug("dispute notify owner failed", exc_info=True)


@router.callback_query(CbReviewCb.filter())
async def cb_review(callback: CallbackQuery, callback_data: CbReviewCb, pool: asyncpg.Pool) -> None:
    from services import community_exchange as ex
    try:
        await ex.add_review(pool, callback_data.oid, author_tg=callback.from_user.id, stars=callback_data.stars)
    except ValueError as e:
        await callback.answer(owner_error(e, html_escape=False), show_alert=True)
        return
    await callback.answer("Спасибо за оценку")
    try:
        if callback.message:
            await callback.message.edit_reply_markup(reply_markup=None)
            await callback.message.answer(
                f"Оценка {'⭐' * callback_data.stars} сохранена. Дописать отзыв словами можно в группе: "
                f"<code>/review {callback_data.oid} текст</code>")
    except Exception:  # noqa: BLE001
        pass


# ── Проекты: команда и вехи ─────────────────────────────────────────────────

VENTURE_HINT = ("Заведите проект одной командой:\n<code>/venture Название проекта\n"
                "Проблема: что решаем и для кого\nРоли: дизайнер, разработчик, маркетолог</code>")


@router.message(Command("venture"), F.chat.type.in_(_GROUP))
async def cmd_venture(message: Message, command: CommandObject, pool: asyncpg.Pool) -> None:
    from services import community_graph as cg
    from services import community_ventures as cv
    com = await _need(message, pool)
    u = message.from_user
    text = (command.args or "").strip()
    if not u or not text:
        await message.reply(VENTURE_HINT)
        return
    lines = text.splitlines()
    title, problem, roles = lines[0].strip(), "", []
    for line in lines[1:]:
        low = line.strip().lower()
        if low.startswith("проблема:"):
            problem = line.split(":", 1)[1].strip()
        elif low.startswith("роли:"):
            roles = cg.split_list(line.split(":", 1)[1])
        elif line.strip():
            problem = (problem + "\n" + line.strip()).strip()
    await soc.touch_member(pool, com["id"], u.id, username=u.username or "", full_name=_name(u))
    try:
        v = await cv.create_venture(pool, com["id"], lead_tg=u.id, title=title, problem=problem, roles=roles)
    except ValueError as e:
        await message.reply(owner_error(e))
        return
    roles_line = ", ".join(r["title"] for r in v["roles"]) or "пока не указаны"
    await message.reply(f"🚀 Проект №{v['id']} «{html.escape(v['title'])}» заведён. Ищем: {html.escape(roles_line)}.\n"
                        f"Участники подают заявку: <code>/join {v['id']} роль</code>. "
                        "Решение по заявкам придёт вам в личные сообщения.")


@router.message(Command("ventures"), F.chat.type.in_(_GROUP))
async def cmd_ventures(message: Message, pool: asyncpg.Pool) -> None:
    from services import community_ventures as cv
    com = await _need(message, pool)
    res = await cv.list_ventures(pool, com["id"], stage="active", viewer="member", limit=10)
    if not res["items"]:
        await message.reply("Открытых проектов пока нет.\n\n" + VENTURE_HINT)
        return
    lines = [f"<b>Проекты сообщества</b> (всего {res['total']}):"]
    lines += [html.escape(cv.venture_text(v)) for v in res["items"]]
    lines.append("\nВ команду: <code>/join номер роль коротко о себе</code>")
    await message.reply("\n".join(lines))


@router.message(Command("join"), F.chat.type.in_(_GROUP))
async def cmd_join(message: Message, command: CommandObject, bot: Bot, pool: asyncpg.Pool) -> None:
    from aiogram.types import InlineKeyboardMarkup
    from services import community_ventures as cv
    com = await _need(message, pool)
    u = message.from_user
    parts = (command.args or "").strip().split(maxsplit=1)
    if not u or not parts or not parts[0].lstrip("№").isdigit():
        await message.reply("Напишите номер проекта и роль: <code>/join 3 дизайнер — делал лендинги для ботов</code>")
        return
    rest = parts[1] if len(parts) > 1 else ""
    # «дизайнер — о себе» или «дизайнер о себе»: роль ищется по началу названия.
    role, _, note = rest.partition("—") if "—" in rest else rest.partition(" ")
    await soc.touch_member(pool, com["id"], u.id, username=u.username or "", full_name=_name(u))
    try:
        app = await cv.apply(pool, com["id"], int(parts[0].lstrip("№")), tg_user_id=u.id,
                             role_title=role.strip(), note=note.strip())
    except ValueError as e:
        await message.reply(owner_error(e))
        return
    who = html.escape(_name(u) + (f" (@{u.username})" if u.username else ""))
    markup = InlineKeyboardMarkup.model_validate({"inline_keyboard": [[
        {"text": "✅ Взять в команду", "callback_data": cv.app_callback("ok", app["id"])},
        {"text": "✖️ Отклонить", "callback_data": cv.app_callback("no", app["id"])}]]})
    try:
        await bot.send_message(app["lead_tg"],
                               f"🙋 Заявка в проект «{html.escape(app['venture_title'])}»\n"
                               f"Роль: {html.escape(app['role_title'])}\nКто: {who}"
                               + (f"\nО себе: {html.escape(app['note'])}" if app["note"] else ""),
                               reply_markup=markup)
        await message.reply("📨 Заявка отправлена автору проекта. Ответ придёт вам в личные сообщения.")
    except Exception:  # noqa: BLE001 — автор мог не открывать бота; заявка видна администрации
        await message.reply("📝 Заявка записана, но автор проекта не открывал бота — уведомление не дошло. "
                            "Её видит администрация сообщества.")


@router.callback_query(CbVentureAppCb.filter())
async def cb_venture_app(callback: CallbackQuery, callback_data: CbVentureAppCb, bot: Bot,
                         pool: asyncpg.Pool) -> None:
    from services import community_ventures as cv
    r = await cv.decide(pool, callback_data.aid, accept=callback_data.action == "ok", by_tg=callback.from_user.id)
    if not r:
        await callback.answer("Заявка уже решена, роль занята или проект не ваш", show_alert=True)
        return
    await callback.answer("Принято в команду" if r["status"] == "accepted" else "Отклонено")
    try:
        if callback.message:
            await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:  # noqa: BLE001
        pass
    text = (f"🎉 Вас взяли в команду проекта «{html.escape(r['venture_title'])}» на роль "
            f"«{html.escape(r['role_title'])}». Автор свяжется с вами."
            if r["status"] == "accepted" else
            f"Заявка в проект «{html.escape(r['venture_title'])}» на роль «{html.escape(r['role_title'])}» "
            "отклонена автором.")
    try:
        await bot.send_message(int(r["tg_user_id"]), text)
    except Exception:  # noqa: BLE001 — человек мог не открывать бота; решение записано
        log.info("venture app %s: ответ не доставлен", callback_data.aid)
