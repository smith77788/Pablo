"""Быстрые действия по новому пользователю из уведомления о нём.

Уведомление («запустил бота», «вступил», «заявка») приходит в канал-приёмник
или в личку владельца с меню кнопок (`bot_event_notify.lead_buttons`). Здесь
их обработка:

* 📇 В CRM — контакт + сделка стадии «Лид» (повтор не плодит вторую);
* 🤖 Написать от бота — от имени бота владельца, через которого пришёл
  человек (текст владелец пишет в личке с главным ботом);
* 👩‍💼 Написать от менеджера — с аккаунта, назначенного виртуальным
  менеджером, операцией ЛС (тот же исполнитель и защита от бана);
* 🔗 Пригласить — подготовить публичную ссылку на ресурс владельца;
* 📋 Карточка и история, 📊 аналитика.

Кнопка несёт только id лида; владелец проверяется запросом
(`lead_desk.get_lead(pool, caller, lead)`), чужой лид — отказ. Многошаговые
действия идут в ЛИЧКЕ владельца с главным ботом, чтобы не засорять канал;
результат дописывается строкой в само уведомление.
"""
from __future__ import annotations

import html
import logging
import re

import aiohttp
import asyncpg
from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.types import CallbackQuery, CopyTextButton, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.callbacks import LeadCb
from bot.states import LeadMessageFSM
from services import lead_desk as ld
from bot.utils.op_helpers import cancel_kb
from bot.utils.picker_cap import cap_note_button as _cap_note
from bot.utils.picker_cap import cap_slice as _cap
from services.logger import log_exc_swallow

log = logging.getLogger(__name__)
router = Router()

# Встроенные шаблоны первого сообщения; свои владелец добавляет кнопкой
# «➕ Новый шаблон» (lead_desk.add_template) или в мини-аппе.
TEMPLATES = ld.BUILTIN_TEMPLATES
_TEMPLATE_BUTTONS = 8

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
    kb.button(text="📄 Выбрать шаблон", callback_data=LeadCb(
        action="wb" if via == "bot" else "wm", lead=lead_id))
    kb.button(text="✖️ Отмена", callback_data=LeadCb(action="x", lead=lead_id))
    kb.adjust(1)
    return kb.as_markup()


def _v(via: str) -> str:
    """Короткий код отправителя для callback_data: b — бот, m — менеджер."""
    return "b" if via in ("b", "bot") else "m"


def _via(code: str) -> str:
    return "bot" if code in ("b", "bot") else "mgr"


def _plain(text: str, limit: int = 190) -> str:
    """HTML-итог → текст всплывающего ответа (лимит Telegram — 200)."""
    t = html.unescape(re.sub(r"<[^>]+>", "", text or ""))
    return t if len(t) <= limit else t[:limit - 1] + "…"


async def _write_menu(pool, owner_id: int, lead_id: int, via: str):
    """Подменю «написать» прямо в уведомлении: шаблоны, свой текст, новый шаблон."""
    v = _v(via)
    kb = InlineKeyboardBuilder()
    templates = await ld.list_templates(pool, owner_id)
    for t in templates[:_TEMPLATE_BUTTONS]:
        kb.button(text="📄 " + t["title"][:40],
                  callback_data=LeadCb(action="tpl", lead=lead_id, arg=f"{v}-{t['key']}"))
    kb.adjust(1)
    kb.row(InlineKeyboardButton(text="✍️ Свой текст", callback_data=LeadCb(
               action="wt", lead=lead_id, arg=v).pack()),
           InlineKeyboardButton(text="➕ Новый шаблон", callback_data=LeadCb(
               action="ta", lead=lead_id, arg=v).pack()))
    _back(kb, lead_id)
    return kb.as_markup()


def _manager_picker(lead_id: int, accounts: list[dict]):
    kb = InlineKeyboardBuilder()
    _shown = _cap(accounts)
    for a in _shown:
        kb.button(text="👩‍💼 " + ld.account_label(a)[:40],
                  callback_data=LeadCb(action="setm", lead=lead_id, arg=str(int(a["id"]))))
    _cap_note(kb, accounts, _shown)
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
                     "из уведомлений о новых пользователях, и сюда же придут ответы "
                     "людей. Аккаунт будет постоянно на связи, а из рассылок «всеми "
                     "аккаунтами» он исключается. Лучше отдельный аккаунт.",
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
        await _open_write_menu(cb, pool, lead, "bot", "бот, которого он запустил")
        return
    mgr = await ld.get_manager(pool, cb.from_user.id)
    if not mgr:
        ctx = _private_ctx(state, bot, cb.from_user.id)
        await _remember_origin(ctx, lead["id"], cb)
        await _ask_manager(cb, bot, pool, lead["id"])
        return
    await _open_write_menu(cb, pool, lead, "mgr", "менеджер " + ld.account_label(mgr))


async def _open_write_menu(cb: CallbackQuery, pool, lead: dict, via: str, sender: str) -> None:
    try:
        markup = await _write_menu(pool, cb.from_user.id, int(lead["id"]), via)
    except Exception:
        log_exc_swallow(log, "lead_actions: меню шаблонов")
        await cb.answer("⚠️ Шаблоны не загрузились, попробуйте ещё раз.", show_alert=True)
        return
    await cb.answer(_plain(f"Отправит: {sender}. Выберите шаблон или «Свой текст»."))
    await _swap_menu(cb, markup)


@router.callback_query(LeadCb.filter(F.action == "wt"))
async def cb_lead_write_own(cb: CallbackQuery, callback_data: LeadCb, bot: Bot,
                            pool: asyncpg.Pool, state: FSMContext) -> None:
    """«✍️ Свой текст»: ввод в личке с ботом, результат — отметкой в уведомлении."""
    lead = await _lead_or_refuse(cb, pool, callback_data.lead)
    if not lead:
        return
    via = _via(callback_data.arg)
    if via == "bot" and not ld.bot_can_write(lead):
        await cb.answer("Бот не может написать этому человеку первым. Напишите от "
                        "менеджера.", show_alert=True)
        return
    await _start_writing(cb, bot, pool, state, lead, via)


@router.callback_query(LeadCb.filter(F.action == "ta"))
async def cb_lead_template_add(cb: CallbackQuery, callback_data: LeadCb, bot: Bot,
                               pool: asyncpg.Pool, state: FSMContext) -> None:
    """«➕ Новый шаблон»: текст — в личке, потом он появится в меню «Написать»."""
    lead = await _lead_or_refuse(cb, pool, callback_data.lead)
    if not lead:
        return
    ctx = _private_ctx(state, bot, cb.from_user.id)
    await ctx.set_state(LeadMessageFSM.waiting_text)
    await ctx.update_data(lead_id=int(lead["id"]), via="tpladd")
    kb = InlineKeyboardBuilder()
    kb.button(text="✖️ Отмена", callback_data=LeadCb(action="x", lead=lead["id"]))
    sent = await _dm(bot, cb.from_user.id,
                     "➕ <b>Новый шаблон сообщения</b>\nПришлите текст. Первая строка "
                     "станет названием кнопки, если начинается с «#», например:\n"
                     "<code># Скидка\nЗдравствуйте! Для вас скидка 10%…</code>",
                     kb.as_markup())
    await cb.answer("Пришлите текст шаблона в личке с ботом." if sent
                    else "Откройте личку с ботом и нажмите /start.", show_alert=not sent)


@router.callback_query(LeadCb.filter(F.action == "setm"))
async def cb_lead_set_manager(cb: CallbackQuery, callback_data: LeadCb, bot: Bot,
                              pool: asyncpg.Pool, state: FSMContext) -> None:
    try:
        acc_id = int(callback_data.arg)
    except ValueError:
        await cb.answer("Кнопка устарела. Откройте список аккаунтов заново.", show_alert=True)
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
        detail = res.get("error") or text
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
        # В журнал — сам текст: из него карточка собирает переписку.
        detail = res.get("error") or text
        op_id = res.get("op_id")
        what = "приглашение" if action == "invite" else "сообщение"
        if res.get("sent"):
            done = (f"✅ Менеджер {html.escape(res.get('manager', ''))} отправил {what}. "
                    "Ответ человека придёт сюда")
        else:
            done = (f"⏳ Менеджер {html.escape(res.get('manager', ''))} отправит {what} "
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


def _after_kb(lead: dict):
    """Под итогом действия: снова меню человека, чтобы не было тупика."""
    from services import bot_event_notify as ben
    return ben.menu_for(lead)


@router.message(LeadMessageFSM.waiting_text, F.chat.type == "private", F.text)
async def on_lead_text(message: Message, bot: Bot, pool: asyncpg.Pool,
                       http: aiohttp.ClientSession, state: FSMContext) -> None:
    text = (message.text or "").strip()
    if text.startswith("/"):
        # Команда посреди ввода — владелец передумал. Текст команды НЕ
        # уходит человеку; ввод снимается, команду надо отправить ещё раз.
        await state.set_state(None)
        await message.answer("Ввод сообщения отменён. Отправьте команду ещё раз "
                             "или откройте меню.", reply_markup=cancel_kb())
        return
    data = await state.get_data()
    lead = await ld.get_lead(pool, message.from_user.id, int(data.get("lead_id") or 0))
    await state.set_state(None)
    if not lead:
        await message.answer("Пользователь не найден: откройте уведомление и нажмите "
                             "кнопку заново.", reply_markup=cancel_kb())
        return
    if len(text) > 4000:
        # Ввод остаётся открытым: можно прислать текст короче или отменить.
        await state.set_state(LeadMessageFSM.waiting_text)
        await message.answer("Слишком длинный текст: до 4000 символов. Пришлите "
                             "короче или отмените.", reply_markup=cancel_kb())
        return
    if data.get("via") == "tpladd":
        title, body = "", text
        if text.startswith("#"):
            first, _, rest = text.partition("\n")
            title, body = first.lstrip("#").strip(), rest.strip()
        try:
            res = await ld.add_template(pool, message.from_user.id, body, title)
        except Exception:
            log_exc_swallow(log, "lead_actions: новый шаблон")
            res = {"ok": False, "error": "База недоступна, попробуйте ещё раз"}
        if not res.get("ok"):
            await state.set_state(LeadMessageFSM.waiting_text)
            await message.answer("⚠️ " + html.escape(res.get("error") or "Шаблон не сохранён")
                                 + ". Пришлите другой текст или отмените.",
                                 reply_markup=cancel_kb())
            return
        await message.answer("✅ Шаблон сохранён: он есть в меню «Написать» у каждого "
                             "нового пользователя. Удалить — в мини-аппе, «Лиды».",
                             reply_markup=_after_kb(lead))
        return
    if data.get("via") == "note":
        try:
            await ld.add_note(pool, message.from_user.id, lead, text)
        except Exception:
            log_exc_swallow(log, "lead_actions: заметка")
            await message.answer("⚠️ Заметку не сохранить, попробуйте ещё раз: "
                                 "откройте уведомление и нажмите «Заметка».",
                                 reply_markup=cancel_kb())
            return
        await ld.log_action(pool, message.from_user.id, lead["id"], "note",
                            detail=text[:100], status="in_crm")
        await _mark_origin(bot, state, lead["id"], f"📝 Заметка в CRM · {_ts()}")
        await message.answer("📝 Заметка сохранена в CRM.", reply_markup=_after_kb(lead))
        return
    result = await _deliver(bot, pool, http, message.from_user.id, lead,
                            data.get("via") or "mgr", text, ctx=state)
    await message.answer(result, parse_mode="HTML", reply_markup=_after_kb(lead))


def _template_ref(arg: str) -> tuple[str, str] | None:
    """arg кнопки шаблона «b-t12» / «m-d0» → (via, ключ).

    Разделитель — дефис: «:» — разделитель самого callback_data, и aiogram
    отказывается собирать кнопку с ним в значении (так прежние кнопки
    шаблонов «bot:0» роняли открытие ввода сообщения).
    """
    code, _, key = (arg or "").partition("-")
    if code not in ("b", "m") or not key:
        return None
    return _via(code), key


@router.callback_query(LeadCb.filter(F.action == "tpl"))
async def cb_lead_template(cb: CallbackQuery, callback_data: LeadCb,
                           pool: asyncpg.Pool) -> None:
    """Шаблон выбран: показать текст и спросить подтверждение (не шлём в один тап)."""
    lead = await _lead_or_refuse(cb, pool, callback_data.lead)
    if not lead:
        return
    ref = _template_ref(callback_data.arg)
    tpl = await ld.get_template(pool, cb.from_user.id, ref[1]) if ref else None
    if not tpl:
        await cb.answer("Шаблон не найден: возможно, его удалили. Нажмите «Написать» "
                        "заново.", show_alert=True)
        return
    via, key = ref
    kb = InlineKeyboardBuilder()
    kb.button(text=f"✅ Отправить «{tpl['title'][:30]}»",
              callback_data=LeadCb(action="tps", lead=lead["id"], arg=f"{_v(via)}-{key}"))
    kb.button(text="← К шаблонам",
              callback_data=LeadCb(action="wb" if via == "bot" else "wm", lead=lead["id"]))
    kb.adjust(1)
    _back(kb, lead["id"])
    await cb.answer(_plain(tpl["body"]), show_alert=True)
    await _swap_menu(cb, kb.as_markup())


@router.callback_query(LeadCb.filter(F.action == "tps"))
async def cb_lead_template_send(cb: CallbackQuery, callback_data: LeadCb, bot: Bot,
                                pool: asyncpg.Pool, http: aiohttp.ClientSession,
                                state: FSMContext) -> None:
    lead = await _lead_or_refuse(cb, pool, callback_data.lead)
    if not lead:
        return
    ref = _template_ref(callback_data.arg)
    tpl = await ld.get_template(pool, cb.from_user.id, ref[1]) if ref else None
    if not tpl:
        await cb.answer("Шаблон не найден: возможно, его удалили. Нажмите «Написать» "
                        "заново.", show_alert=True)
        return
    ctx = _private_ctx(state, bot, cb.from_user.id)
    await _remember_origin(ctx, lead["id"], cb)
    result = await _deliver(bot, pool, http, cb.from_user.id, lead, ref[0], tpl["body"],
                            ctx=ctx)
    from services import bot_event_notify as ben
    # Текст уведомления не трогаем (его дописывает _mark_origin) — только
    # меню возвращается к действиям по человеку.
    await _swap_menu(cb, ben.menu_for(lead))
    await cb.answer(_plain(result), show_alert=result.startswith("⚠️"))


@router.callback_query(LeadCb.filter(F.action == "x"))
async def cb_lead_cancel(cb: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(None)
    await cb.answer("Отменено")
    try:
        await cb.message.edit_text("Отменено.")
    except Exception:
        log_exc_swallow(log, "lead_actions: отмена")


# ── 🔗 Пригласить ──────────────────────────────────────────────────────────

_INVITE_KEY = re.compile(r"[bc][1-9][0-9]{0,18}")
_PUBLIC_TG_LINK = re.compile(r"https://t[.]me/([A-Za-z][A-Za-z0-9_]{3,31})")
_INVITE_PAGE_SIZE = 12
_INVITE_PAGE_KEY = re.compile(r"([bc])([0-9]{1,4})")
_DB_UNAVAILABLE = "⚠️ Не удалось загрузить список. Попробуйте ещё раз."


def _manual_invite_rows(resources: list[dict], prefix: str) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    seen: set[str] = set()
    for resource in resources:
        key = resource.get("key") or ""
        match = _PUBLIC_TG_LINK.fullmatch(resource.get("url") or "")
        if not key.startswith(prefix) or not _INVITE_KEY.fullmatch(key) or not match:
            continue
        username = match[1]
        if username.casefold() in seen:
            continue
        seen.add(username.casefold())
        title = str(resource.get("title") or "").strip()
        # Different destinations can share a title. Keep @username visible.
        suffix = f"@{username}"
        text = suffix if not title or title.casefold() == suffix.casefold() else f"{title[:26]} · {suffix}"
        rows.append((key, text))
    return rows


def _invite_menu_is_private(cb: CallbackQuery) -> bool:
    chat = getattr(cb.message, "chat", None)
    return chat is not None and chat.type == "private" and chat.id == cb.from_user.id


async def _invite_picker(cb: CallbackQuery, lead_id: int, bot: Bot, pool, *,
                         prefix: str, replace: bool = False, page: int = 0) -> None:
    lead = await _lead_or_refuse(cb, pool, lead_id)
    if not lead:
        return
    owner = cb.from_user.id
    try:
        if prefix == "c":
            # Query each destination type separately. A full channel list must
            # not crowd all bots out of the second menu (or vice versa).
            destinations = await pool.fetch(
                "SELECT DISTINCT ON (lower(ltrim(username,'@'))) id, title, username FROM managed_channels "
                "WHERE owner_id=$1 AND username ~ '^@?[A-Za-z][A-Za-z0-9_]{3,31}$' "
                "ORDER BY lower(ltrim(username,'@')), id DESC LIMIT $2 OFFSET $3",
                owner, _INVITE_PAGE_SIZE + 1, page * _INVITE_PAGE_SIZE)
            resources = [
                {"key": f"c{row['id']}", "title": row["title"],
                 "url": f"https://t.me/{row['username'].lstrip('@')}"}
                for row in destinations
            ]
        else:
            destinations = await pool.fetch(
                "SELECT DISTINCT ON (lower(ltrim(username,'@'))) bot_id, first_name, username FROM managed_bots "
                "WHERE added_by=$1 AND is_active AND bot_id<>$2 "
                "AND username ~ '^@?[A-Za-z][A-Za-z0-9_]{3,31}$' "
                "ORDER BY lower(ltrim(username,'@')), added_at DESC, bot_id DESC LIMIT $3 OFFSET $4",
                owner, int(lead.get("source_bot_id") or 0), _INVITE_PAGE_SIZE + 1,
                page * _INVITE_PAGE_SIZE)
            resources = [
                {"key": f"b{row['bot_id']}", "title": row["first_name"],
                 "url": f"https://t.me/{row['username'].lstrip('@')}"}
                for row in destinations
            ]
    except Exception:
        log_exc_swallow(log, "lead_actions: список публичных ссылок")
        await cb.answer(_DB_UNAVAILABLE, show_alert=True)
        return
    rows = _manual_invite_rows(resources, prefix)
    if not rows and not page:
        await cb.answer(
            "Нет доступной публичной ссылки. Проверьте @username и что ресурс добавлен в ваш аккаунт.",
            show_alert=True,
        )
        return
    kb = InlineKeyboardBuilder()
    for key, text in rows[:_INVITE_PAGE_SIZE]:
        kb.button(text=text, callback_data=LeadCb(action="iv", lead=lead_id, arg=key))
    kb.adjust(1)
    nav = []
    if page:
        nav.append(InlineKeyboardButton(text="← Предыдущие", callback_data=LeadCb(
            action="ivpage", lead=lead_id, arg=f"{prefix}{page-1}").pack()))
    if len(rows) > _INVITE_PAGE_SIZE and page < 9999:
        nav.append(InlineKeyboardButton(text="Следующие →", callback_data=LeadCb(
            action="ivpage", lead=lead_id, arg=f"{prefix}{page+1}").pack()))
    if nav:
        kb.row(*nav)
    prompt = ("🔗 Выберите ресурс, чтобы скопировать публичную ссылку. Бот никому её не отправит."
              if rows else "На этой странице больше нет ресурсов. Вернитесь к предыдущим.")
    if nav:
        prompt += f"\nСтраница {page+1}."
    if replace and _invite_menu_is_private(cb):
        try:
            await cb.message.edit_text(prompt, reply_markup=kb.as_markup())
            await cb.answer()
            return
        except Exception:
            log_exc_swallow(log, "lead_actions: возврат к списку ресурсов")
    sent = await _dm(bot, owner, prompt, kb.as_markup())
    await cb.answer("Выберите ресурс в личке с ботом." if sent
                    else "Откройте личку с ботом и нажмите /start.", show_alert=not sent)


@router.callback_query(LeadCb.filter(F.action == "inv"))
async def cb_lead_invite(cb: CallbackQuery, callback_data: LeadCb, bot: Bot,
                         pool: asyncpg.Pool) -> None:
    await _invite_picker(cb, callback_data.lead, bot, pool, prefix="c")


@router.callback_query(LeadCb.filter(F.action == "iv"))
async def cb_lead_invite_pick(cb: CallbackQuery, callback_data: LeadCb,
                              pool: asyncpg.Pool) -> None:
    owner = cb.from_user.id
    if not _invite_menu_is_private(cb):
        await cb.answer("Выберите ресурс в личке с ботом.", show_alert=True)
        return
    lead = await _lead_or_refuse(cb, pool, callback_data.lead)
    if not lead:
        return
    key = callback_data.arg
    if not _INVITE_KEY.fullmatch(key) or int(key[1:]) > 2**63 - 1:
        await cb.answer("Кнопка устарела. Откройте меню ссылки заново.", show_alert=True)
        return
    try:
        resource = await ld.resolve_resource(pool, owner, key)
    except Exception:
        log_exc_swallow(log, "lead_actions: чтение публичной ссылки")
        await cb.answer("⚠️ Ссылка сейчас недоступна. Попробуйте ещё раз.", show_alert=True)
        return
    link = resource.get("url") if resource else None
    if not link or not _PUBLIC_TG_LINK.fullmatch(link):
        await cb.answer("Публичная ссылка недоступна. Выберите другой ресурс.", show_alert=True)
        return
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="📋 Скопировать ссылку", copy_text=CopyTextButton(text=link)))
    kb.row(InlineKeyboardButton(text="↗ Открыть ресурс", url=link))
    note = ""
    if key.startswith("b"):
        # Bot API 10.5: t.me/botinvite/<бот> — Telegram сам предложит выбрать
        # людей, и бот сможет писать им первым. Открывается только у ВЛАДЕЛЬЦА
        # бота (аккаунт, создавший его в BotFather), у остальных — ошибка.
        kb.row(InlineKeyboardButton(text="🤝 Пригласить в бота через Telegram",
                                    url=ld.botinvite_url(_PUBLIC_TG_LINK.fullmatch(link)[1])))
        note = ("\n\n🤝 «Пригласить в бота через Telegram» работает только у владельца "
                "бота: того аккаунта, который создал его в @BotFather. С другого "
                "аккаунта Telegram покажет ошибку — тогда отправьте человеку ссылку.")
    kb.row(InlineKeyboardButton(text="← К списку ресурсов", callback_data=LeadCb(
        action="ivback", lead=lead["id"], arg=key[0]).pack()))
    try:
        await cb.message.edit_text(
            f"🔗 <b>{html.escape(resource['title'])}</b>\n"
            f"<code>{html.escape(link)}</code>\n\n"
            "Скопируйте ссылку, если человек согласился её получить. Ничего не отправлено."
            + note,
            parse_mode="HTML", reply_markup=kb.as_markup(), disable_web_page_preview=True)
    except Exception:
        log_exc_swallow(log, "lead_actions: показ публичной ссылки")
        await cb.answer("Не удалось открыть ссылку. Откройте меню заново.", show_alert=True)
        return
    await cb.answer()


@router.callback_query(LeadCb.filter(F.action == "ivback"))
async def cb_lead_invite_back(cb: CallbackQuery, callback_data: LeadCb, bot: Bot,
                              pool: asyncpg.Pool) -> None:
    prefix = callback_data.arg
    if prefix not in {"b", "c"}:
        await cb.answer("Кнопка устарела. Откройте меню ссылки заново.", show_alert=True)
        return
    await _invite_picker(cb, callback_data.lead, bot, pool, prefix=prefix, replace=True)


@router.callback_query(LeadCb.filter(F.action == "ivpage"))
async def cb_lead_invite_page(cb: CallbackQuery, callback_data: LeadCb, bot: Bot,
                              pool: asyncpg.Pool) -> None:
    match = _INVITE_PAGE_KEY.fullmatch(callback_data.arg)
    if not match or not _invite_menu_is_private(cb):
        await cb.answer("Откройте актуальный список ресурсов в личке с ботом.", show_alert=True)
        return
    await _invite_picker(cb, callback_data.lead, bot, pool,
                         prefix=match[1], replace=True, page=int(match[2]))


@router.callback_query(LeadCb.filter(F.action == "ivs"))
async def cb_lead_invite_legacy(cb: CallbackQuery) -> None:
    await cb.answer("Кнопка устарела. Откройте меню, чтобы скопировать публичную ссылку.",
                    show_alert=True)


# ── 📋 Карточка и 📊 аналитика ────────────────────────────────────────────

def _card_text(lead: dict, phone: str | None, actions: list[dict], stage: str | None,
               phone_state: str | None = None) -> str:
    ident = {"id": lead["tg_user_id"], "username": lead.get("username") or "",
             "first_name": lead.get("first_name") or "",
             "last_name": lead.get("last_name") or "",
             "language_code": lead.get("language_code") or "",
             "is_premium": lead.get("is_premium")}
    src = ld.KINDS.get(lead.get("source_kind") or "", "пришёл")
    where = html.escape(lead.get("source_title") or "")
    lines = [f"📋 <b>{ld.recipient_label(lead)}</b>", ld.identity_block(ident, phone, phone_state), "",
             f"Откуда: {src}{(' — ' + where) if where else ''}",
             f"Событий: {int(lead.get('events') or 1)}, первое — "
             f"{lead['first_seen_at']:%d.%m.%Y %H:%M} UTC",
             f"Статус: {ld.STATUS_LABELS.get(lead.get('status') or 'new', lead.get('status'))}"]
    if lead.get("replies"):
        lines.append(f"Ответов менеджеру: {int(lead['replies'])}")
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
    phone = await ld.lookup_phone(pool, owner, lead["tg_user_id"]) or lead.get("tg_phone")
    phone_state = lead.get("phone_state")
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
    try:
        talk = ld.dialog_text(await ld.dialog(pool, owner, lead["id"]))
    except Exception:
        log_exc_swallow(log, "lead_actions: переписка")
        talk = ""
    ctx = _private_ctx(state, bot, owner)
    await _remember_origin(ctx, lead["id"], cb)
    from services import bot_event_notify as ben
    card = _card_text(lead, phone, actions, stage, phone_state)
    if talk and len(card) + len(talk) + 2 <= _MSG_LIMIT:
        card += "\n\n" + talk
    sent = await _dm(bot, owner, card, ben.menu_for(lead))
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


# ── Подменю прямо в уведомлении ────────────────────────────────────────────

def _batch_row(markup) -> list | None:
    """Строка «← Ко всем в сводке» текущего меню, если оно открыто из сводки."""
    for row in getattr(markup, "inline_keyboard", None) or ():
        for btn in row:
            if str(getattr(btn, "callback_data", "") or "").startswith("lead:bl:"):
                return list(row)
    return None


async def _swap_menu(cb: CallbackQuery, markup) -> None:
    """Сменить меню под сообщением, сохранив возврат к сводке нескольких людей."""
    keep = _batch_row(getattr(cb.message, "reply_markup", None))
    if keep and markup is not None and not _batch_row(markup):
        from aiogram.types import InlineKeyboardMarkup
        markup = InlineKeyboardMarkup(inline_keyboard=[*markup.inline_keyboard, keep])
    try:
        await cb.message.edit_reply_markup(reply_markup=markup)
    except Exception:
        log_exc_swallow(log, "lead_actions: смена меню")


# ── Сводка о нескольких людях ──────────────────────────────────────────────

@router.callback_query(LeadCb.filter(F.action == "pick"))
async def cb_lead_pick(cb: CallbackQuery, callback_data: LeadCb, pool: asyncpg.Pool) -> None:
    """Человек в сводке → его меню в том же сообщении."""
    lead = await _lead_or_refuse(cb, pool, callback_data.lead)
    if not lead:
        return
    from services import bot_event_notify as ben
    bid = int(callback_data.arg) if callback_data.arg.isdigit() else None
    await cb.answer(_plain(f"{ld.recipient_label(lead)} · ID {int(lead['tg_user_id'])}"))
    await _swap_menu(cb, ben.menu_for(lead, batch_id=bid))


@router.callback_query(LeadCb.filter(F.action == "bl"))
async def cb_lead_batch_list(cb: CallbackQuery, callback_data: LeadCb,
                             pool: asyncpg.Pool) -> None:
    """«← Ко всем в сводке»: снова кнопки всех людей."""
    from services import bot_event_notify as ben
    if not callback_data.arg.isdigit():
        await cb.answer("Кнопка устарела. Откройте человека из нового уведомления.",
                        show_alert=True)
        return
    try:
        leads = await ld.batch_leads(pool, cb.from_user.id, int(callback_data.arg))
    except Exception:
        log_exc_swallow(log, "lead_actions: сводка")
        await cb.answer("⚠️ База недоступна, попробуйте ещё раз.", show_alert=True)
        return
    if not leads:
        await cb.answer(_NOT_YOURS, show_alert=True)
        return
    await cb.answer()
    try:
        await cb.message.edit_reply_markup(reply_markup=ben.batch_buttons(
            int(callback_data.arg), [(int(x["id"]), ben.batch_label(x)) for x in leads]))
    except Exception:
        log_exc_swallow(log, "lead_actions: возврат к сводке")


def _back(kb: InlineKeyboardBuilder, lead_id: int) -> None:
    kb.row(InlineKeyboardButton(text="← Назад", callback_data=LeadCb(
        action="back", lead=lead_id).pack()))


@router.callback_query(LeadCb.filter(F.action == "back"))
async def cb_lead_back(cb: CallbackQuery, callback_data: LeadCb, pool: asyncpg.Pool) -> None:
    lead = await _lead_or_refuse(cb, pool, callback_data.lead)
    if not lead:
        return
    from services import bot_event_notify as ben
    await cb.answer()
    await _swap_menu(cb, ben.menu_for(lead))


@router.callback_query(LeadCb.filter(F.action == "stg"))
async def cb_lead_stage_menu(cb: CallbackQuery, callback_data: LeadCb,
                             pool: asyncpg.Pool) -> None:
    lead = await _lead_or_refuse(cb, pool, callback_data.lead)
    if not lead:
        return
    from services.contacts_hub.crm_engine import STAGE_LABELS
    kb = InlineKeyboardBuilder()
    for key, label in STAGE_LABELS.items():
        kb.button(text=label, callback_data=LeadCb(action="stg2", lead=lead["id"], arg=key))
    kb.adjust(3)
    _back(kb, lead["id"])
    await cb.answer("Выберите стадию воронки")
    await _swap_menu(cb, kb.as_markup())


@router.callback_query(LeadCb.filter(F.action == "stg2"))
async def cb_lead_stage(cb: CallbackQuery, callback_data: LeadCb, bot: Bot,
                        pool: asyncpg.Pool, state: FSMContext) -> None:
    lead = await _lead_or_refuse(cb, pool, callback_data.lead)
    if not lead:
        return
    from services import bot_event_notify as ben
    from services.contacts_hub.crm_engine import BadStage
    try:
        res = await ld.set_stage(pool, cb.from_user.id, lead, callback_data.arg)
    except BadStage:
        await cb.answer("Кнопка устарела. Откройте выбор стадии заново.", show_alert=True)
        return
    except Exception:
        log_exc_swallow(log, "lead_actions: стадия")
        await cb.answer("⚠️ Стадию не сохранить, попробуйте ещё раз.", show_alert=True)
        return
    await ld.log_action(pool, cb.from_user.id, lead["id"], "stage",
                        detail=res["stage_label"], status="in_crm")
    await cb.answer(f"🎯 Стадия: «{res['stage_label']}»")
    await _swap_menu(cb, ben.menu_for(lead))
    ctx = _private_ctx(state, bot, cb.from_user.id)
    await _remember_origin(ctx, lead["id"], cb)
    await _mark_origin(bot, ctx, lead["id"],
                       f"🎯 Стадия CRM: «{html.escape(res['stage_label'])}» · {_ts()}")


@router.callback_query(LeadCb.filter(F.action == "ib"))
async def cb_lead_invite_bot_menu(cb: CallbackQuery, callback_data: LeadCb, bot: Bot,
                                  pool: asyncpg.Pool) -> None:
    await _invite_picker(cb, callback_data.lead, bot, pool, prefix="b")


_REMIND_KB_ORDER = ("1h", "3h", "1d", "3d", "7d")


@router.callback_query(LeadCb.filter(F.action == "rem"))
async def cb_lead_remind_menu(cb: CallbackQuery, callback_data: LeadCb,
                              pool: asyncpg.Pool) -> None:
    lead = await _lead_or_refuse(cb, pool, callback_data.lead)
    if not lead:
        return
    kb = InlineKeyboardBuilder()
    for key in _REMIND_KB_ORDER:
        kb.button(text="⏰ " + ld.REMIND_OPTIONS[key][1],
                  callback_data=LeadCb(action="rem2", lead=lead["id"], arg=key))
    kb.adjust(2)
    _back(kb, lead["id"])
    await cb.answer("Когда напомнить связаться?")
    await _swap_menu(cb, kb.as_markup())


@router.callback_query(LeadCb.filter(F.action == "rem2"))
async def cb_lead_remind(cb: CallbackQuery, callback_data: LeadCb, bot: Bot,
                         pool: asyncpg.Pool, state: FSMContext) -> None:
    lead = await _lead_or_refuse(cb, pool, callback_data.lead)
    if not lead:
        return
    if callback_data.arg not in ld.REMIND_OPTIONS:
        await cb.answer("Кнопка устарела. Откройте выбор срока заново.", show_alert=True)
        return
    from services import bot_event_notify as ben
    kb = InlineKeyboardBuilder()
    kb.button(text="📋 Карточка", callback_data=LeadCb(action="card", lead=lead["id"]))
    if ld.bot_can_write(lead):
        kb.button(text="🤖 Написать от бота", callback_data=LeadCb(action="wb", lead=lead["id"]))
    kb.button(text="👩‍💼 От менеджера", callback_data=LeadCb(action="wm", lead=lead["id"]))
    kb.adjust(1)
    try:
        res = await ld.schedule_reminder(pool, cb.from_user.id, lead, callback_data.arg,
                                         reply_markup=kb.as_markup())
    except Exception:
        log_exc_swallow(log, "lead_actions: напоминание")
        await cb.answer("⚠️ Напоминание не поставить, попробуйте ещё раз.", show_alert=True)
        return
    await ld.log_action(pool, cb.from_user.id, lead["id"], "remind",
                        ok=bool(res["queued"]), detail=res["label"])
    if not res["queued"]:
        await cb.answer("Срок записан в CRM, но очередь напоминаний не приняла его.",
                        show_alert=True)
    else:
        await cb.answer(f"⏰ Напомню {res['label']}")
    await _swap_menu(cb, ben.menu_for(lead))
    ctx = _private_ctx(state, bot, cb.from_user.id)
    await _remember_origin(ctx, lead["id"], cb)
    await _mark_origin(bot, ctx, lead["id"], f"⏰ Напоминание {res['label']} · {_ts()}")


@router.callback_query(LeadCb.filter(F.action == "note"))
async def cb_lead_note(cb: CallbackQuery, callback_data: LeadCb, bot: Bot,
                       pool: asyncpg.Pool, state: FSMContext) -> None:
    lead = await _lead_or_refuse(cb, pool, callback_data.lead)
    if not lead:
        return
    ctx = _private_ctx(state, bot, cb.from_user.id)
    await _remember_origin(ctx, lead["id"], cb)
    await ctx.set_state(LeadMessageFSM.waiting_text)
    await ctx.update_data(lead_id=int(lead["id"]), via="note")
    kb = InlineKeyboardBuilder()
    kb.button(text="✖️ Отмена", callback_data=LeadCb(action="x", lead=lead["id"]))
    sent = await _dm(bot, cb.from_user.id,
                     f"📝 Заметка о {ld.recipient_label(lead)}\nНапишите текст — он "
                     "ляжет в CRM как касание «Заметка». Человек её не увидит.",
                     kb.as_markup())
    await cb.answer("Напишите заметку в личке с ботом." if sent
                    else "Откройте личку с ботом и нажмите /start.", show_alert=not sent)


@router.callback_query(LeadCb.filter(F.action == "fav"))
async def cb_lead_favorite(cb: CallbackQuery, callback_data: LeadCb,
                           pool: asyncpg.Pool) -> None:
    lead = await _lead_or_refuse(cb, pool, callback_data.lead)
    if not lead:
        return
    try:
        fav = await ld.toggle_favorite(pool, cb.from_user.id, lead)
    except Exception:
        log_exc_swallow(log, "lead_actions: избранное")
        await cb.answer("⚠️ Не удалось, попробуйте ещё раз.", show_alert=True)
        return
    await ld.log_action(pool, cb.from_user.id, lead["id"], "favorite",
                        detail="добавлен" if fav else "убран", status="in_crm")
    await cb.answer("⭐ В избранном контактов" if fav else "Убран из избранного")


@router.callback_query(LeadCb.filter(F.action == "opt"))
async def cb_lead_opt_out(cb: CallbackQuery, callback_data: LeadCb, bot: Bot,
                          pool: asyncpg.Pool, state: FSMContext) -> None:
    lead = await _lead_or_refuse(cb, pool, callback_data.lead)
    if not lead:
        return
    try:
        targets = await ld.opt_out(pool, cb.from_user.id, lead)
    except Exception:
        log_exc_swallow(log, "lead_actions: не писать")
        await cb.answer("⚠️ Не удалось, попробуйте ещё раз.", show_alert=True)
        return
    await ld.log_action(pool, cb.from_user.id, lead["id"], "opt_out",
                        detail=", ".join(targets))
    await cb.answer("🚫 Больше не пишем: рассылки ЛС и инвайты его пропустят. "
                    "Снять отметку можно в карточке контакта.", show_alert=True)
    ctx = _private_ctx(state, bot, cb.from_user.id)
    await _remember_origin(ctx, lead["id"], cb)
    await _mark_origin(bot, ctx, lead["id"], f"🚫 Не писать · {_ts()}")


@router.callback_query(LeadCb.filter(F.action == "kick"))
async def cb_lead_kick_confirm(cb: CallbackQuery, callback_data: LeadCb,
                               pool: asyncpg.Pool) -> None:
    lead = await _lead_or_refuse(cb, pool, callback_data.lead)
    if not lead:
        return
    kb = InlineKeyboardBuilder()
    kb.button(text="🚷 Да, исключить", callback_data=LeadCb(action="kk2", lead=lead["id"]))
    _back(kb, lead["id"])
    await cb.answer(f"Исключить из «{lead.get('source_title') or 'чата'}»? "
                    "Вернуться по ссылке он сможет.", show_alert=True)
    await _swap_menu(cb, kb.as_markup())


@router.callback_query(LeadCb.filter(F.action == "kk2"))
async def cb_lead_kick(cb: CallbackQuery, callback_data: LeadCb, bot: Bot,
                       pool: asyncpg.Pool, http: aiohttp.ClientSession,
                       state: FSMContext) -> None:
    lead = await _lead_or_refuse(cb, pool, callback_data.lead)
    if not lead:
        return
    from services import bot_event_notify as ben
    res = await ld.kick(pool, http, bot, cb.from_user.id, lead)
    await ld.log_action(pool, cb.from_user.id, lead["id"], "kick", ok=bool(res.get("ok")),
                        detail=res.get("error") or "")
    await _swap_menu(cb, ben.menu_for(lead))
    if not res.get("ok"):
        await cb.answer("⚠️ " + res.get("error", "Не удалось"), show_alert=True)
        return
    await cb.answer("🚷 Исключён из чата")
    ctx = _private_ctx(state, bot, cb.from_user.id)
    await _remember_origin(ctx, lead["id"], cb)
    await _mark_origin(bot, ctx, lead["id"], f"🚷 Исключён из чата · {_ts()}")
