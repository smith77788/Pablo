"""Быстрые действия по новому пользователю из уведомления о нём.

Уведомление («запустил бота», «вступил», «заявка») приходит в канал-приёмник
или в личку владельца с меню кнопок (`bot_event_notify.lead_buttons`). Здесь
их обработка:

* 📇 В CRM — контакт + сделка стадии «Лид» (повтор не плодит вторую);
* 🤖 Написать от бота — от имени бота владельца, через которого пришёл
  человек (текст владелец пишет в личке с главным ботом);
* 👩‍💼 Написать от менеджера — с аккаунта, назначенного виртуальным
  менеджером, операцией ЛС (тот же исполнитель и защита от бана);
* 🔗 Пригласить — ссылка на публичный канал/бота владельца, от бота или от
  менеджера;
* 📋 Карточка и история, 📊 аналитика.

Кнопка несёт только id лида; владелец проверяется запросом
(`lead_desk.get_lead(pool, caller, lead)`), чужой лид — отказ. Многошаговые
действия идут в ЛИЧКЕ владельца с главным ботом, чтобы не засорять канал;
результат дописывается строкой в само уведомление.
"""
from __future__ import annotations

import html
import logging

import aiohttp
import asyncpg
from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.types import CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.callbacks import LeadCb
from bot.states import LeadMessageFSM
from services import lead_desk as ld
from services.logger import log_exc_swallow

log = logging.getLogger(__name__)
router = Router()

# Шаблоны первого сообщения. Владелец может написать и своё.
TEMPLATES = [
    ("👋 Приветствие", "Здравствуйте! Спасибо, что заглянули. Подскажите, что вас "
                      "интересует — с радостью помогу."),
    ("🎁 Предложение", "Здравствуйте! У нас для новых участников есть специальное "
                      "предложение. Рассказать подробнее?"),
]

_NOT_YOURS = "⛔️ Этот пользователь пришёл не к вашим ботам и каналам."
_MSG_LIMIT = 4096


def _private_ctx(state: FSMContext, bot: Bot, user_id: int) -> FSMContext:
    """Состояние ЛИЧКИ владельца с ботом (кнопку жали в канале)."""
    return FSMContext(storage=state.storage,
                      key=StorageKey(bot_id=bot.id, chat_id=user_id, user_id=user_id))


async def _remember_origin(ctx: FSMContext, lead_id: int, cb: CallbackQuery) -> None:
    """Запомнить уведомление, в которое потом дописать результат."""
    msg = cb.message
    if not msg or not getattr(msg, "chat", None):
        return
    data = await ctx.get_data()
    origins = dict(data.get("lead_origins") or {})
    origins[str(lead_id)] = {
        "chat": msg.chat.id, "msg": msg.message_id,
        "text": (msg.html_text or "")[:_MSG_LIMIT],
        "markup": msg.reply_markup.model_dump(mode="json", exclude_none=True)
        if msg.reply_markup else None,
    }
    # Держим только свежие — данные живут в хранилище FSM.
    if len(origins) > 20:
        for k in list(origins)[:-20]:
            origins.pop(k, None)
    await ctx.update_data(lead_origins=origins)


async def _mark_origin(bot: Bot, ctx: FSMContext, lead_id: int, line: str) -> None:
    """Дописать строку результата в уведомление (кнопки остаются)."""
    data = await ctx.get_data()
    origins = dict(data.get("lead_origins") or {})
    o = origins.get(str(lead_id))
    if not o:
        return
    text = (o.get("text") or "") + "\n" + line
    if len(text) > _MSG_LIMIT:
        return
    try:
        await bot.edit_message_text(text, chat_id=o["chat"], message_id=o["msg"],
                                    parse_mode="HTML", reply_markup=o.get("markup"),
                                    disable_web_page_preview=True)
        o["text"] = text
        origins[str(lead_id)] = o
        await ctx.update_data(lead_origins=origins)
    except Exception:
        log_exc_swallow(log, "lead_actions: отметка в уведомлении")


async def _dm(bot: Bot, user_id: int, text: str, markup=None) -> bool:
    try:
        await bot.send_message(user_id, text, parse_mode="HTML", reply_markup=markup,
                               disable_web_page_preview=True)
        return True
    except Exception:
        log_exc_swallow(log, "lead_actions: личка владельца")
        return False


async def _lead_or_refuse(cb: CallbackQuery, pool, lead_id: int) -> dict | None:
    try:
        lead = await ld.get_lead(pool, cb.from_user.id, lead_id)
    except Exception:
        log_exc_swallow(log, "lead_actions: чтение лида")
        await cb.answer("⚠️ База недоступна, попробуйте ещё раз.", show_alert=True)
        return None
    if not lead:
        await cb.answer(_NOT_YOURS, show_alert=True)
    return lead


def _ts() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).strftime("%d.%m %H:%M UTC")


# ── 📇 В CRM ───────────────────────────────────────────────────────────────

@router.callback_query(LeadCb.filter(F.action == "crm"))
async def cb_lead_crm(cb: CallbackQuery, callback_data: LeadCb, bot: Bot,
                      pool: asyncpg.Pool, state: FSMContext) -> None:
    lead = await _lead_or_refuse(cb, pool, callback_data.lead)
    if not lead:
        return
    try:
        res = await ld.to_crm(pool, cb.from_user.id, lead)
    except Exception:
        log_exc_swallow(log, "lead_actions: в CRM")
        await ld.log_action(pool, cb.from_user.id, lead["id"], "crm", ok=False,
                            detail="ошибка записи")
        await cb.answer("⚠️ Не удалось завести в CRM. Попробуйте ещё раз.", show_alert=True)
        return
    ctx = _private_ctx(state, bot, cb.from_user.id)
    await _remember_origin(ctx, lead["id"], cb)
    if res["created"]:
        await ld.log_action(pool, cb.from_user.id, lead["id"], "crm",
                            detail=res["stage_label"], status="in_crm")
        await cb.answer(f"📇 Добавлен в CRM: стадия «{res['stage_label']}»")
        await _mark_origin(bot, ctx, lead["id"],
                           f"📇 В CRM: «{html.escape(res['stage_label'])}» · {_ts()}")
    else:
        await cb.answer(f"Уже в CRM: стадия «{res['stage_label']}»", show_alert=True)


# ── ✉️ Написать: от бота / от менеджера ────────────────────────────────────

def _prompt_kb(lead_id: int, via: str):
    kb = InlineKeyboardBuilder()
    for i, (label, _text) in enumerate(TEMPLATES):
        kb.button(text=label, callback_data=LeadCb(action="tpl", lead=lead_id, arg=f"{via}:{i}"))
    kb.button(text="✖️ Отмена", callback_data=LeadCb(action="x", lead=lead_id))
    kb.adjust(*([1] * (len(TEMPLATES) + 1)))
    return kb.as_markup()


def _manager_picker(lead_id: int, accounts: list[dict]):
    kb = InlineKeyboardBuilder()
    for a in accounts:
        kb.button(text="👩‍💼 " + ld.account_label(a)[:40],
                  callback_data=LeadCb(action="setm", lead=lead_id, arg=str(int(a["id"]))))
    kb.adjust(1)
    return kb.as_markup()


async def _ask_manager(cb: CallbackQuery, bot: Bot, pool, lead_id: int) -> None:
    accounts = await ld.manager_candidates(pool, cb.from_user.id)
    if not accounts:
        await cb.answer("Виртуальный менеджер не назначен, и живых аккаунтов нет. "
                        "Добавьте аккаунт в разделе «Аккаунты».", show_alert=True)
        return
    sent = await _dm(bot, cb.from_user.id,
                     "👩‍💼 <b>Назначьте виртуального менеджера</b>\n"
                     "С этого аккаунта будут уходить личные сообщения и приглашения "
                     "из уведомлений о новых пользователях. Лучше отдельный "
                     "аккаунт, который не участвует в рассылках.",
                     _manager_picker(lead_id, accounts))
    await cb.answer("Выберите менеджера — отправил список в личку с ботом."
                    if sent else "Откройте личку с ботом и нажмите /start.",
                    show_alert=not sent)


async def _start_writing(cb: CallbackQuery, bot: Bot, pool, state: FSMContext,
                         lead: dict, via: str) -> None:
    ctx = _private_ctx(state, bot, cb.from_user.id)
    if cb.message and cb.message.chat.id != cb.from_user.id:
        await _remember_origin(ctx, lead["id"], cb)
    if via == "bot":
        sender = "бот, которого он запустил"
    else:
        mgr = await ld.get_manager(pool, cb.from_user.id)
        sender = f"менеджер {html.escape(ld.account_label(mgr or {}))}"
    await ctx.set_state(LeadMessageFSM.waiting_text)
    await ctx.update_data(lead_id=int(lead["id"]), via=via)
    sent = await _dm(bot, cb.from_user.id,
                     f"✉️ Сообщение для {ld.recipient_label(lead)}\n"
                     f"Отправит: {sender}.\n\n"
                     "Напишите текст ответом на это сообщение или выберите шаблон.",
                     _prompt_kb(int(lead["id"]), via))
    await cb.answer("Напишите текст в личке с ботом." if sent
                    else "Откройте личку с ботом и нажмите /start.", show_alert=not sent)


@router.callback_query(LeadCb.filter(F.action.in_({"wb", "wm"})))
async def cb_lead_write(cb: CallbackQuery, callback_data: LeadCb, bot: Bot,
                        pool: asyncpg.Pool, state: FSMContext) -> None:
    lead = await _lead_or_refuse(cb, pool, callback_data.lead)
    if not lead:
        return
    if callback_data.action == "wb":
        if not ld.bot_can_write(lead):
            await cb.answer("Бот не может написать этому человеку первым: он не "
                            "запускал бота. Напишите от менеджера.", show_alert=True)
            return
        await _start_writing(cb, bot, pool, state, lead, "bot")
        return
    if not await ld.get_manager(pool, cb.from_user.id):
        ctx = _private_ctx(state, bot, cb.from_user.id)
        await _remember_origin(ctx, lead["id"], cb)
        await _ask_manager(cb, bot, pool, lead["id"])
        return
    await _start_writing(cb, bot, pool, state, lead, "mgr")


@router.callback_query(LeadCb.filter(F.action == "setm"))
async def cb_lead_set_manager(cb: CallbackQuery, callback_data: LeadCb, bot: Bot,
                              pool: asyncpg.Pool, state: FSMContext) -> None:
    try:
        acc_id = int(callback_data.arg)
    except ValueError:
        await cb.answer("Неверный аккаунт.", show_alert=True)
        return
    if not await ld.set_manager(pool, cb.from_user.id, acc_id):
        await cb.answer("Аккаунт не найден среди ваших живых.", show_alert=True)
        return
    mgr = await ld.get_manager(pool, cb.from_user.id)
    try:
        await cb.message.edit_text(
            f"👩‍💼 Виртуальный менеджер: <b>{html.escape(ld.account_label(mgr or {}))}</b>",
            parse_mode="HTML")
    except Exception:
        log_exc_swallow(log, "lead_actions: подтверждение менеджера")
    await cb.answer("Менеджер назначен")
    if callback_data.lead:
        lead = await ld.get_lead(pool, cb.from_user.id, callback_data.lead)
        if lead:
            await _start_writing(cb, bot, pool, state, lead, "mgr")


async def _deliver(bot: Bot, pool, http, owner_id: int, lead: dict, via: str,
                   text: str, *, action: str = "message", url: str | None = None,
                   ctx: FSMContext | None = None) -> str:
    """Отправить и записать. Возвращает строку результата для владельца."""
    if via == "bot":
        markup = ({"inline_keyboard": [[{"text": "Перейти", "url": url}]]} if url else None)
        res = await ld.send_from_bot(pool, http, owner_id, lead, html.escape(text),
                                     reply_markup=markup)
        ok = res.get("ok")
        detail = res.get("error") or ("@" + res.get("bot", ""))
        op_id = None
        done = f"✅ Бот отправил {'приглашение' if action == 'invite' else 'сообщение'}"
    else:
        try:
            res = await ld.send_from_manager(pool, owner_id, lead, text)
        except PermissionError as e:
            res = {"ok": False, "error": str(e) or "Требуется подписка"}
        except Exception:
            log_exc_swallow(log, "lead_actions: ЛС от менеджера")
            res = {"ok": False, "error": "Не удалось поставить отправку"}
        ok = res.get("ok")
        detail = res.get("error") or res.get("manager", "")
        op_id = res.get("op_id")
        done = (f"⏳ Менеджер {html.escape(res.get('manager', ''))} отправит "
                f"{'приглашение' if action == 'invite' else 'сообщение'} "
                f"(операция №{op_id}, итог — в «Операциях»)")
    status = ("invited" if action == "invite" else "messaged") if ok else None
    await ld.log_action(pool, owner_id, lead["id"], action, via=via, ok=bool(ok),
                        detail=detail, op_id=op_id, status=status)
    if not ok:
        return "⚠️ " + html.escape(str(res.get("error") or "Не отправлено"))
    await ld.crm_touch(pool, owner_id, lead,
                       ("Приглашение: " if action == "invite" else "Сообщение: ") + text)
    if ctx is not None:
        who = "бота" if via == "bot" else "менеджера"
        what = "🔗 Приглашение" if action == "invite" else "✉️ Сообщение"
        await _mark_origin(bot, ctx, lead["id"], f"{what} от {who} · {_ts()}")
    return done


@router.message(LeadMessageFSM.waiting_text, F.chat.type == "private", F.text)
async def on_lead_text(message: Message, bot: Bot, pool: asyncpg.Pool,
                       http: aiohttp.ClientSession, state: FSMContext) -> None:
    text = (message.text or "").strip()
    if text.startswith("/"):
        # Команда посреди ввода — владелец передумал. Текст команды НЕ
        # уходит человеку; ввод снимается, команду надо отправить ещё раз.
        await state.set_state(None)
        await message.answer("Ввод сообщения отменён. Отправьте команду ещё раз.")
        return
    data = await state.get_data()
    lead = await ld.get_lead(pool, message.from_user.id, int(data.get("lead_id") or 0))
    await state.set_state(None)
    if not lead:
        await message.answer("Пользователь не найден.")
        return
    if len(text) > 4000:
        await message.answer("Слишком длинный текст: до 4000 символов.")
        return
    result = await _deliver(bot, pool, http, message.from_user.id, lead,
                            data.get("via") or "mgr", text, ctx=state)
    await message.answer(result, parse_mode="HTML")


@router.callback_query(LeadCb.filter(F.action == "tpl"))
async def cb_lead_template(cb: CallbackQuery, callback_data: LeadCb, bot: Bot,
                           pool: asyncpg.Pool, http: aiohttp.ClientSession,
                           state: FSMContext) -> None:
    lead = await _lead_or_refuse(cb, pool, callback_data.lead)
    if not lead:
        return
    via, _, idx = callback_data.arg.partition(":")
    try:
        text = TEMPLATES[int(idx)][1]
    except (ValueError, IndexError):
        await cb.answer("Шаблон не найден.", show_alert=True)
        return
    await state.set_state(None)
    result = await _deliver(bot, pool, http, cb.from_user.id, lead,
                            "bot" if via == "bot" else "mgr", text, ctx=state)
    await cb.answer()
    try:
        await cb.message.edit_text(result, parse_mode="HTML")
    except Exception:
        await _dm(bot, cb.from_user.id, result)


@router.callback_query(LeadCb.filter(F.action == "x"))
async def cb_lead_cancel(cb: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(None)
    await cb.answer("Отменено")
    try:
        await cb.message.edit_text("Отменено.")
    except Exception:
        log_exc_swallow(log, "lead_actions: отмена")


# ── 🔗 Пригласить ──────────────────────────────────────────────────────────

@router.callback_query(LeadCb.filter(F.action == "inv"))
async def cb_lead_invite(cb: CallbackQuery, callback_data: LeadCb, bot: Bot,
                         pool: asyncpg.Pool, state: FSMContext) -> None:
    lead = await _lead_or_refuse(cb, pool, callback_data.lead)
    if not lead:
        return
    res = await ld.invite_resources(pool, cb.from_user.id,
                                    exclude_bot_id=int(lead.get("source_bot_id") or 0))
    if not res:
        await cb.answer("Нет публичных каналов или ботов, куда пригласить: "
                        "приглашение — это ссылка, у ресурса нужен @username.",
                        show_alert=True)
        return
    ctx = _private_ctx(state, bot, cb.from_user.id)
    await _remember_origin(ctx, lead["id"], cb)
    kb = InlineKeyboardBuilder()
    for r in res:
        kb.button(text=r["title"], callback_data=LeadCb(action="iv", lead=lead["id"],
                                                        arg=r["key"]))
    kb.adjust(1)
    sent = await _dm(bot, cb.from_user.id,
                     f"🔗 Куда пригласить {ld.recipient_label(lead)}?", kb.as_markup())
    await cb.answer("Выберите ресурс в личке с ботом." if sent
                    else "Откройте личку с ботом и нажмите /start.", show_alert=not sent)


@router.callback_query(LeadCb.filter(F.action == "iv"))
async def cb_lead_invite_pick(cb: CallbackQuery, callback_data: LeadCb,
                              pool: asyncpg.Pool) -> None:
    lead = await _lead_or_refuse(cb, pool, callback_data.lead)
    if not lead:
        return
    resource = await ld.resolve_resource(pool, cb.from_user.id, callback_data.arg)
    if not resource:
        await cb.answer("Ресурс не найден среди ваших.", show_alert=True)
        return
    kb = InlineKeyboardBuilder()
    if ld.bot_can_write(lead):
        kb.button(text="🤖 От бота", callback_data=LeadCb(
            action="ivs", lead=lead["id"], arg=f"{callback_data.arg}:bot"))
    kb.button(text="👩‍💼 От менеджера", callback_data=LeadCb(
        action="ivs", lead=lead["id"], arg=f"{callback_data.arg}:mgr"))
    kb.adjust(2)
    await cb.answer()
    await cb.message.edit_text(
        f"🔗 Приглашение в «{html.escape(resource['title'])}» для "
        f"{ld.recipient_label(lead)}.\nОт чьего имени отправить?\n\n"
        f"<i>{html.escape(ld.invite_text(resource))}</i>",
        parse_mode="HTML", reply_markup=kb.as_markup(), disable_web_page_preview=True)


@router.callback_query(LeadCb.filter(F.action == "ivs"))
async def cb_lead_invite_send(cb: CallbackQuery, callback_data: LeadCb, bot: Bot,
                              pool: asyncpg.Pool, http: aiohttp.ClientSession,
                              state: FSMContext) -> None:
    lead = await _lead_or_refuse(cb, pool, callback_data.lead)
    if not lead:
        return
    key, _, via = callback_data.arg.partition(":")
    resource = await ld.resolve_resource(pool, cb.from_user.id, key)
    if not resource:
        await cb.answer("Ресурс не найден среди ваших.", show_alert=True)
        return
    if via != "bot" and not await ld.get_manager(pool, cb.from_user.id):
        await _ask_manager(cb, bot, pool, 0)
        return
    result = await _deliver(bot, pool, http, cb.from_user.id, lead,
                            "bot" if via == "bot" else "mgr", ld.invite_text(resource),
                            action="invite", url=resource["url"], ctx=state)
    await cb.answer()
    await cb.message.edit_text(result, parse_mode="HTML")


# ── 📋 Карточка и 📊 аналитика ────────────────────────────────────────────

def _card_text(lead: dict, phone: str | None, actions: list[dict], stage: str | None) -> str:
    ident = {"id": lead["tg_user_id"], "username": lead.get("username") or "",
             "first_name": lead.get("first_name") or "",
             "last_name": lead.get("last_name") or "",
             "language_code": lead.get("language_code") or "",
             "is_premium": lead.get("is_premium")}
    src = ld.KINDS.get(lead.get("source_kind") or "", "пришёл")
    where = html.escape(lead.get("source_title") or "")
    lines = [f"📋 <b>{ld.recipient_label(lead)}</b>", ld.identity_block(ident, phone), "",
             f"Откуда: {src}{(' — ' + where) if where else ''}",
             f"Событий: {int(lead.get('events') or 1)}, первое — "
             f"{lead['first_seen_at']:%d.%m.%Y %H:%M} UTC",
             f"Статус: {ld.STATUS_LABELS.get(lead.get('status') or 'new', lead.get('status'))}"]
    if stage:
        lines.append(f"CRM: «{html.escape(stage)}»")
    if actions:
        lines += ["", "<b>Последние действия</b>"]
        for a in actions:
            label = ld.ACTION_LABELS.get(a["action"], a["action"])
            via = ld.VIA_LABELS.get(a.get("via") or "", "")
            mark = "" if a.get("ok") else " — не удалось"
            detail = html.escape(a.get("detail") or "")
            lines.append(f"{a['created_at']:%d.%m %H:%M} {label} {via}{mark}"
                         + (f" ({detail})" if detail and not a.get("ok") else ""))
    return "\n".join(lines)


@router.callback_query(LeadCb.filter(F.action == "card"))
async def cb_lead_card(cb: CallbackQuery, callback_data: LeadCb, bot: Bot,
                       pool: asyncpg.Pool, state: FSMContext) -> None:
    lead = await _lead_or_refuse(cb, pool, callback_data.lead)
    if not lead:
        return
    owner = cb.from_user.id
    phone = await ld.lookup_phone(pool, owner, lead["tg_user_id"])
    stage = None
    if lead.get("contact_id"):
        try:
            from services.contacts_hub import crm_engine
            crm = await crm_engine.get_crm_data(pool, owner, str(lead["contact_id"]))
            if crm:
                stage = crm_engine.STAGE_LABELS.get(crm.get("stage"), crm.get("stage"))
        except Exception:
            log_exc_swallow(log, "lead_actions: стадия CRM")
    actions = await ld.recent_actions(pool, owner, lead["id"])
    ctx = _private_ctx(state, bot, owner)
    await _remember_origin(ctx, lead["id"], cb)
    kb = InlineKeyboardBuilder()
    kb.button(text="📇 В CRM", callback_data=LeadCb(action="crm", lead=lead["id"]))
    kb.button(text="🔗 Пригласить", callback_data=LeadCb(action="inv", lead=lead["id"]))
    if ld.bot_can_write(lead):
        kb.button(text="🤖 От бота", callback_data=LeadCb(action="wb", lead=lead["id"]))
    kb.button(text="👩‍💼 От менеджера", callback_data=LeadCb(action="wm", lead=lead["id"]))
    kb.button(text="📊 Аналитика", callback_data=LeadCb(action="stats"))
    kb.adjust(2, 2, 1)
    sent = await _dm(bot, owner, _card_text(lead, phone, actions, stage), kb.as_markup())
    await cb.answer("Карточка — в личке с ботом." if sent
                    else "Откройте личку с ботом и нажмите /start.", show_alert=not sent)


async def _stats_message(pool, owner_id: int) -> str:
    try:
        return ld.stats_text(await ld.stats(pool, owner_id, 7), 7)
    except Exception:
        log_exc_swallow(log, "lead_actions: аналитика")
        return "⚠️ Аналитика сейчас недоступна."


@router.callback_query(LeadCb.filter(F.action == "stats"))
async def cb_lead_stats(cb: CallbackQuery, bot: Bot, pool: asyncpg.Pool) -> None:
    await cb.answer()
    await _dm(bot, cb.from_user.id, await _stats_message(pool, cb.from_user.id))


@router.message(Command("leads"), F.chat.type == "private")
async def cmd_leads(message: Message, pool: asyncpg.Pool) -> None:
    """/leads — аналитика по новым пользователям и действиям из уведомлений."""
    await message.answer(await _stats_message(pool, message.from_user.id),
                         parse_mode="HTML")
