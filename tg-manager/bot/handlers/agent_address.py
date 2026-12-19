"""Адрес представителя за минуту: /agent в главном боте.

Путь новичка — четыре касания: согласие по целям → имя одной строкой →
правила одним нажатием → готовая ссылка. Здесь же управление адресом (пауза,
цены, согласия, экспорт, удаление) и решения владельца по заявкам («Да / Нет /
Отвечу сам»). Логика и база — services/agent_address.py.

id из кнопки — ввод нажавшего: каждое действие с адресом или заявкой идёт
через функцию сервиса с owner_id = callback.from_user.id.
"""
from __future__ import annotations

import html
import json
import logging

import aiohttp
import asyncpg
from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import BufferedInputFile, CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.callbacks import AgentAddrCb
from bot.utils import agent_address_ui as ui
from bot.utils.op_helpers import cancel_kb, safe_answer
from services import agent_address as aa

log = logging.getLogger(__name__)
router = Router()

_OPTIONAL = ui.OPTIONAL


class AgentAddrFSM(StatesGroup):
    wait_name = State()
    wait_slug = State()
    wait_prices = State()
    wait_reply = State()


async def _show(target, text: str, markup) -> None:
    """Отредактировать экран кнопки или ответить новым сообщением."""
    if isinstance(target, CallbackQuery):
        try:
            await target.message.edit_text(text, reply_markup=markup, parse_mode="HTML",
                                           disable_web_page_preview=True)
            return
        except Exception:
            target = target.message
    await target.answer(text, reply_markup=markup, parse_mode="HTML", disable_web_page_preview=True)


async def _begin(target, state: FSMContext, origin: str = "") -> None:
    await state.clear()
    await state.update_data(aa_consents=[], aa_origin=origin)
    text, kb = ui.consent_screen(set())
    await _show(target, text, kb)


# ── Вход ─────────────────────────────────────────────────────────────────────

@router.message(Command("agent"))
async def cmd_agent(message: Message, state: FSMContext, pool: asyncpg.Pool) -> None:
    if message.chat.type != "private":
        return
    if await aa.my_addresses(pool, message.from_user.id):
        await state.clear()
        text, kb = await ui.list_screen(pool, message.from_user.id)
        await message.answer(text, reply_markup=kb, parse_mode="HTML")
        return
    await _begin(message, state)


@router.message(CommandStart(deep_link=True, magic=F.args.startswith(aa.GROWTH_START_PREFIX)))
async def start_from_address(message: Message, command: CommandObject, state: FSMContext,
                             pool: asyncpg.Pool) -> None:
    """Пришёл по кнопке «Получить свой адрес» у чужого адреса."""
    if message.chat.type != "private":
        return
    origin = (command.args or "")[len(aa.GROWTH_START_PREFIX):]
    ok, origin = aa.validate_slug(origin)
    if await aa.my_addresses(pool, message.from_user.id):
        text, kb = await ui.list_screen(pool, message.from_user.id)
        await message.answer(text, reply_markup=kb, parse_mode="HTML")
        return
    await _begin(message, state, origin if ok else "")


@router.callback_query(AgentAddrCb.filter(F.action == "new"))
async def cb_new(callback: CallbackQuery, state: FSMContext) -> None:
    await safe_answer(callback)
    await _begin(callback, state)


@router.callback_query(AgentAddrCb.filter(F.action == "cancel"))
async def cb_cancel(callback: CallbackQuery, state: FSMContext) -> None:
    await safe_answer(callback)
    await state.clear()
    await _show(callback, "Хорошо, адрес не создан. Вернуться можно командой /agent.", None)


@router.callback_query(AgentAddrCb.filter(F.action == "tog"))
async def cb_toggle(callback: CallbackQuery, callback_data: AgentAddrCb, state: FSMContext) -> None:
    await safe_answer(callback)
    if not 0 <= callback_data.item < len(_OPTIONAL):
        return
    data = await state.get_data()
    chosen = set(data.get("aa_consents") or [])
    chosen ^= {_OPTIONAL[callback_data.item]}
    await state.update_data(aa_consents=sorted(chosen))
    text, kb = ui.consent_screen(chosen)
    await _show(callback, text, kb)


@router.callback_query(AgentAddrCb.filter(F.action == "agree"))
async def cb_agree(callback: CallbackQuery, state: FSMContext) -> None:
    await safe_answer(callback)
    data = await state.get_data()
    # Согласие — это нажатие владельца на экране с текстом целей.
    await state.update_data(aa_consents=sorted(set(data.get("aa_consents") or []) | {"serve"}),
                            aa_kind="person")
    await state.set_state(AgentAddrFSM.wait_name)
    await _show(callback,
                "Как вас представлять? Одной строкой: имя, запятая, чем занимаетесь.\n"
                "Например: <i>Анна, маникюр на Подоле</i>", cancel_kb())


async def _free_slug(pool, base: str, owner_id: int) -> str:
    ok, slug = aa.validate_slug(base)
    if not ok:
        slug = aa.suggest_slug("my agent")
    if await aa.slug_free(pool, slug, owner_id):
        return slug
    for n in range(2, 40):
        cand = f"{slug[:28]}_{n}"
        if aa.validate_slug(cand)[0] and await aa.slug_free(pool, cand, owner_id):
            return cand
    return f"{slug[:20]}_{owner_id % 100000}"


@router.message(AgentAddrFSM.wait_name, F.text)
async def got_name(message: Message, state: FSMContext, pool: asyncpg.Pool) -> None:
    raw = (message.text or "").strip()
    if raw.startswith("/"):
        return
    name, _, about = raw.partition(",")
    name, about = name.strip()[:60], about.strip()[:120]
    if len(name) < 2:
        await message.answer("Напишите имя хотя бы из двух букв.", reply_markup=cancel_kb())
        return
    slug = await _free_slug(pool, aa.suggest_slug(name, about), message.from_user.id)
    await state.update_data(aa_name=name, aa_about=about, aa_slug=slug)
    await state.set_state(None)
    data = await state.get_data()
    text, kb = ui.preset_screen(name, about, slug, data.get("aa_kind") or "person")
    await message.answer(text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(AgentAddrCb.filter(F.action == "kind"))
async def cb_kind(callback: CallbackQuery, state: FSMContext) -> None:
    await safe_answer(callback)
    data = await state.get_data()
    if not data.get("aa_name"):
        return
    kind = "person" if data.get("aa_kind") == "business" else "business"
    await state.update_data(aa_kind=kind)
    text, kb = ui.preset_screen(data["aa_name"], data.get("aa_about") or "", data["aa_slug"], kind)
    await _show(callback, text, kb)


@router.callback_query(AgentAddrCb.filter(F.action == "slug"))
async def cb_slug(callback: CallbackQuery, state: FSMContext) -> None:
    await safe_answer(callback)
    await state.set_state(AgentAddrFSM.wait_slug)
    await _show(callback, "Напишите имя адреса латиницей: 4–32 буквы, цифры или «_».", cancel_kb())


@router.message(AgentAddrFSM.wait_slug, F.text)
async def got_slug(message: Message, state: FSMContext, pool: asyncpg.Pool) -> None:
    ok, slug = aa.validate_slug(message.text or "")
    if not ok:
        await message.answer(slug, reply_markup=cancel_kb())
        return
    if not await aa.slug_free(pool, slug, message.from_user.id):
        await message.answer("Это имя или очень похожее уже занято. Попробуйте другое.",
                             reply_markup=cancel_kb())
        return
    await state.update_data(aa_slug=slug)
    await state.set_state(None)
    data = await state.get_data()
    text, kb = ui.preset_screen(data.get("aa_name") or "", data.get("aa_about") or "", slug,
                              data.get("aa_kind") or "person")
    await message.answer(text, reply_markup=kb, parse_mode="HTML")


@router.callback_query(AgentAddrCb.filter(F.action == "preset"))
async def cb_preset(callback: CallbackQuery, callback_data: AgentAddrCb, state: FSMContext,
                    pool: asyncpg.Pool) -> None:
    await safe_answer(callback)
    data = await state.get_data()
    if not data.get("aa_name"):
        return
    if callback_data.item == 0:
        await _create(callback, state, pool, aa.default_rules("collect"))
        return
    await state.update_data(aa_discount=callback_data.item if callback_data.item in (5, 10) else 0,
                            aa_prices_for=0)
    await state.set_state(AgentAddrFSM.wait_prices)
    await _show(callback, ui.PRICES_HINT, ui.skip_kb())


@router.callback_query(AgentAddrCb.filter(F.action == "noprices"))
async def cb_noprices(callback: CallbackQuery, state: FSMContext, pool: asyncpg.Pool) -> None:
    await safe_answer(callback)
    data = await state.get_data()
    await state.set_state(None)
    if data.get("aa_prices_for"):
        return
    disc = int(data.get("aa_discount") or 0)
    await _create(callback, state, pool,
                  aa.default_rules("discount" if disc else "collect", max_discount_pct=disc))


@router.message(AgentAddrFSM.wait_prices, F.text)
async def got_prices(message: Message, state: FSMContext, pool: asyncpg.Pool) -> None:
    prices = aa.parse_price_list(message.text or "")
    if not prices:
        await message.answer("Не нашёл ни одной строки «товар — цена». Пример:\n"
                             "<i>Маникюр — 600 грн</i>", parse_mode="HTML", reply_markup=ui.skip_kb())
        return
    data = await state.get_data()
    await state.set_state(None)
    addr_id = int(data.get("aa_prices_for") or 0)
    if addr_id:
        addr = await aa.get_owned(pool, message.from_user.id, addr_id)
        if not addr:
            return
        rules = aa._rules_of(addr)
        rules["prices"] = prices
        if rules["preset"] == "collect":
            rules["preset"] = "prices"
        await aa.update_rules(pool, message.from_user.id, addr_id, rules)
        addr = await aa.get_owned(pool, message.from_user.id, addr_id)
        text, kb = await ui.manage_screen(pool, message.from_user.id, addr)
        await message.answer(f"Цены обновлены: {len(prices)} поз.\n\n" + text, reply_markup=kb,
                             parse_mode="HTML", disable_web_page_preview=True)
        return
    disc = int(data.get("aa_discount") or 0)
    await _create(message, state, pool, aa.default_rules("discount" if disc else "prices",
                                                         prices=prices, max_discount_pct=disc))


async def _create(target, state: FSMContext, pool, rules: dict) -> None:
    data = await state.get_data()
    owner_id = target.from_user.id
    try:
        addr = await aa.create_address(
            pool, owner_id, name=data.get("aa_name") or "", about=data.get("aa_about") or "",
            slug=data.get("aa_slug") or "", kind=data.get("aa_kind") or "person", rules=rules,
            purposes=data.get("aa_consents") or [], origin_slug=data.get("aa_origin") or None)
    except aa.AddressError as e:
        await _show(target, f"Не получилось: {html.escape(str(e))}", None)
        return
    await state.clear()
    text, kb = await ui.manage_screen(pool, owner_id, addr)
    await _show(target, "🎉 <b>Адрес готов.</b>\n\n" + text, kb)


# ── Управление ───────────────────────────────────────────────────────────────

@router.callback_query(AgentAddrCb.filter(F.action == "list"))
async def cb_list(callback: CallbackQuery, state: FSMContext, pool: asyncpg.Pool) -> None:
    await safe_answer(callback)
    await state.clear()
    text, kb = await ui.list_screen(pool, callback.from_user.id)
    await _show(callback, text, kb)


async def _reopen(callback: CallbackQuery, pool, address_id: int, note: str = "") -> None:
    addr = await aa.get_owned(pool, callback.from_user.id, address_id)
    if not addr:
        await _show(callback, "Адрес не найден.", None)
        return
    text, kb = await ui.manage_screen(pool, callback.from_user.id, addr)
    await _show(callback, (note + "\n\n" if note else "") + text, kb)


@router.callback_query(AgentAddrCb.filter(F.action == "open"))
async def cb_open(callback: CallbackQuery, callback_data: AgentAddrCb, pool: asyncpg.Pool) -> None:
    await safe_answer(callback)
    await _reopen(callback, pool, callback_data.item)


@router.callback_query(AgentAddrCb.filter(F.action.in_({"pause", "resume"})))
async def cb_pause(callback: CallbackQuery, callback_data: AgentAddrCb, pool: asyncpg.Pool) -> None:
    await safe_answer(callback)
    paused = callback_data.action == "pause"
    await aa.set_paused(pool, callback.from_user.id, callback_data.item, paused)
    await _reopen(callback, pool, callback_data.item)


@router.callback_query(AgentAddrCb.filter(F.action.in_({"c0", "c1", "c2"})))
async def cb_consent(callback: CallbackQuery, callback_data: AgentAddrCb, pool: asyncpg.Pool) -> None:
    await safe_answer(callback)
    purpose = _OPTIONAL[int(callback_data.action[1:])]
    addr = await aa.get_owned(pool, callback.from_user.id, callback_data.item)
    if not addr:
        return
    on = purpose not in await aa.active_purposes(pool, addr["id"])
    await aa.set_consent(pool, callback.from_user.id, addr["id"], purpose, on)
    await _reopen(callback, pool, addr["id"])


@router.callback_query(AgentAddrCb.filter(F.action == "prices"))
async def cb_prices(callback: CallbackQuery, callback_data: AgentAddrCb, state: FSMContext,
                    pool: asyncpg.Pool) -> None:
    await safe_answer(callback)
    if not await aa.get_owned(pool, callback.from_user.id, callback_data.item):
        return
    await state.update_data(aa_prices_for=callback_data.item)
    await state.set_state(AgentAddrFSM.wait_prices)
    await _show(callback, ui.PRICES_HINT, cancel_kb())


@router.callback_query(AgentAddrCb.filter(F.action == "own"))
async def cb_own(callback: CallbackQuery, callback_data: AgentAddrCb, pool: asyncpg.Pool,
                 bot: Bot) -> None:
    """Своё имя: владелец сам создаёт бота по ссылке Manager Mode."""
    from services import managed_bots as mb
    await safe_answer(callback)
    addr = await aa.get_owned(pool, callback.from_user.id, callback_data.item)
    if not addr:
        return
    username = aa.own_bot_username(addr["slug"])
    try:
        me = await bot.get_me()
        link = mb.build_creation_link(me.username or "", username, addr["display_name"])
    except ValueError:
        await _reopen(callback, pool, addr["id"], "Ссылку создания бота собрать не удалось.")
        return
    await aa.claim_own_bot(pool, callback.from_user.id, addr["id"], username)
    text, kb = ui.own_name_screen(addr, username, link)
    await _show(callback, text, kb)


@router.callback_query(AgentAddrCb.filter(F.action == "unown"))
async def cb_unown(callback: CallbackQuery, callback_data: AgentAddrCb, pool: asyncpg.Pool) -> None:
    await safe_answer(callback)
    ok = await aa.detach_own_bot(pool, callback.from_user.id, callback_data.item)
    await _reopen(callback, pool, callback_data.item,
                  "Адрес снова на общем боте. Ваш бот остался у вас." if ok else "")


@router.callback_query(AgentAddrCb.filter(F.action == "export"))
async def cb_export(callback: CallbackQuery, callback_data: AgentAddrCb, pool: asyncpg.Pool) -> None:
    await safe_answer(callback)
    payload = await aa.export_address(pool, callback.from_user.id, callback_data.item)
    if not payload:
        return
    body = json.dumps(payload, ensure_ascii=False, indent=2, default=str).encode("utf-8")
    await callback.message.answer_document(
        BufferedInputFile(body, filename=f"agent-address-{payload['address']['slug']}.json"),
        caption="Всё, что Infragram хранит по этому адресу.")


@router.callback_query(AgentAddrCb.filter(F.action == "del"))
async def cb_del(callback: CallbackQuery, callback_data: AgentAddrCb, pool: asyncpg.Pool) -> None:
    await safe_answer(callback)
    addr = await aa.get_owned(pool, callback.from_user.id, callback_data.item)
    if not addr:
        return
    kb = InlineKeyboardBuilder()
    kb.button(text="🗑 Да, удалить навсегда", callback_data=AgentAddrCb(action="delok", item=addr["id"]))
    kb.button(text="◀️ Назад", callback_data=AgentAddrCb(action="open", item=addr["id"]))
    kb.adjust(1)
    await _show(callback,
                f"Удалить адрес a-{html.escape(addr['slug'])}? Ссылка перестанет работать, "
                "переписка и заявки сотрутся. Имя 30 дней будет закреплено за вами, "
                "чтобы его не занял кто-то другой.", kb.as_markup())


@router.callback_query(AgentAddrCb.filter(F.action == "delok"))
async def cb_delok(callback: CallbackQuery, callback_data: AgentAddrCb, pool: asyncpg.Pool) -> None:
    await safe_answer(callback)
    ok = await aa.delete_address(pool, callback.from_user.id, callback_data.item)
    text, kb = await ui.list_screen(pool, callback.from_user.id)
    await _show(callback, ("Адрес удалён.\n\n" if ok else "") + text, kb)


# ── Решения по заявкам ───────────────────────────────────────────────────────

@router.callback_query(AgentAddrCb.filter(F.action == "reqs"))
async def cb_reqs(callback: CallbackQuery, pool: asyncpg.Pool) -> None:
    await safe_answer(callback)
    for r in await aa.pending_requests(pool, callback.from_user.id, limit=5):
        if isinstance(r.get("terms"), str):
            try:
                r["terms"] = json.loads(r["terms"])
            except ValueError:
                r["terms"] = {}
        addr = {"slug": r["slug"], "display_name": r["display_name"]}
        await callback.message.answer(aa.owner_card(addr, r, {}), parse_mode="HTML",
                                      reply_markup=aa.owner_markup(r["id"]))


@router.callback_query(AgentAddrCb.filter(F.action.in_({"yes", "no"})))
async def cb_decide(callback: CallbackQuery, callback_data: AgentAddrCb, pool: asyncpg.Pool,
                    http: aiohttp.ClientSession) -> None:
    await safe_answer(callback)
    req = await aa.decide_request(pool, http, callback.from_user.id, callback_data.item,
                                  callback_data.action)
    mark = ("✅ Вы ответили «Да», посетитель получил ответ." if callback_data.action == "yes"
            else "❌ Вы ответили «Нет», посетитель получил вежливый отказ.")
    if not req:
        mark = "По этой заявке уже есть решение."
    try:
        await callback.message.edit_text((callback.message.html_text or "") + "\n\n" + mark,
                                         parse_mode="HTML")
    except Exception:
        await callback.message.answer(mark)


@router.callback_query(AgentAddrCb.filter(F.action == "self"))
async def cb_self(callback: CallbackQuery, callback_data: AgentAddrCb, state: FSMContext,
                  pool: asyncpg.Pool) -> None:
    await safe_answer(callback)
    owned = await pool.fetchval(
        "SELECT id FROM agent_address_requests WHERE id=$1 AND owner_id=$2 AND status='pending'",
        int(callback_data.item), int(callback.from_user.id))
    if not owned:
        await callback.message.answer("По этой заявке уже есть решение.")
        return
    await state.set_state(AgentAddrFSM.wait_reply)
    await state.update_data(aa_reply_for=int(owned))
    await callback.message.answer("Напишите ответ посетителю. Он уйдёт от вашего имени, "
                                  "подписанный вами, а не представителем.",
                                  reply_markup=cancel_kb())


@router.message(AgentAddrFSM.wait_reply, F.text)
async def got_reply(message: Message, state: FSMContext, pool: asyncpg.Pool,
                    http: aiohttp.ClientSession) -> None:
    data = await state.get_data()
    await state.clear()
    req = await aa.decide_request(pool, http, message.from_user.id, int(data.get("aa_reply_for") or 0),
                                  "self", reply_text=message.text or "")
    kb = InlineKeyboardBuilder()
    kb.button(text="🔗 Мои адреса", callback_data=AgentAddrCb(action="list"))
    await message.answer("Отправил посетителю." if req else "По этой заявке уже есть решение.",
                         reply_markup=kb.as_markup())


# ── Боты-хозяева (администратор) ─────────────────────────────────────────────

@router.message(Command("agent_hosts"))
async def cmd_hosts(message: Message, command: CommandObject, pool: asyncpg.Pool) -> None:
    """/agent_hosts — список; /agent_hosts <bot_id> — сделать своего бота хозяином."""
    if message.from_user.id not in aa.admin_ids():
        return
    arg = (command.args or "").strip()
    if arg.isdigit():
        ok = await aa.add_host(pool, message.from_user.id, int(arg))
        await message.answer("Бот стал хозяином адресов." if ok else
                             "Не вышло: нужен ваш активный бот из списка ботов.")
    hosts = await aa.list_hosts(pool)
    lines = ["<b>Боты-хозяева адресов</b>"] + [
        f"@{html.escape(h.get('username') or '?')} · {h['load']}/{h['capacity']}"
        f"{'' if h['is_active'] else ' · выключен'}" for h in hosts]
    if not hosts:
        lines.append("Пока нет. Добавьте: /agent_hosts &lt;bot_id&gt;")
    await message.answer("\n".join(lines), parse_mode="HTML")
