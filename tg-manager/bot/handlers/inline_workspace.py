"""Private, read-only Telegram workbench. No posting or queue mutations here."""
import asyncio
import logging
from html import escape

import asyncpg
from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.filters.callback_data import CallbackData
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message, WebAppInfo

from bot.callbacks import AccCb, ChanCb, GuardCb, SubCb
from services import op_status
from services.inline_catalog import (
    BY_CARD_KEY, CARDS, CATEGORIES, PREVIEW_CARD_PREFIX, PREVIEW_CATEGORY_PREFIX,
    PREVIEW_SEARCH_PREFIX, WORKSPACE_PREFIX, preview_page, search_cards_from_key,
)

router = Router(name="private_inline_workspace")
log = logging.getLogger(__name__)


class WorkspaceCb(CallbackData, prefix="igw"):
    view: str
    key: str = ""
    page: int = 0


def btn(text: str, view: str, key: str = "", page: int = 0, *, style: str | None = None) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=WorkspaceCb(
        view=view, key=key, page=page).pack(), style=style)


def native(text, cb):
    return InlineKeyboardButton(text=text, callback_data=cb.pack())


def home_button():
    return btn("🏠 Рабочий стол", "home")


def markup(rows):
    return InlineKeyboardMarkup(inline_keyboard=rows)


def app_button(text: str, route: str = "") -> InlineKeyboardButton | None:
    from bot.handlers.start import _app_entry_url
    from config import MINI_APP_URL

    url = _app_entry_url(MINI_APP_URL)
    if not url:
        return None
    return InlineKeyboardButton(text=text, web_app=WebAppInfo(url=f"{url}#{route}" if route else url),
                                style="primary")


def home():
    rows = [
        [btn("📊 Сводка", "stats", style="primary"), btn("📋 Мои операции", "ops", style="primary")],
        [native("📱 Аккаунты", AccCb(action="menu")), native("📡 Каналы", ChanCb(action="menu"))],
        [native("🛡 Модерация", GuardCb(action="menu")), btn("🧰 Инструменты", "catalog")],
        [btn("↗ Поделиться карточкой", "share")],
    ]
    app = app_button("Открыть Mini App")
    if app:
        rows.append([app])
    return ("<b>Infragram · Рабочий стол</b>\n\n"
            "Проверяйте свои операции и состояние прямо в Telegram. Для работы "
            "с ресурсами откройте нужный раздел. Публикация карточек вынесена отдельно.\n\n"
            "Вернуться сюда можно командой /work.",
            markup(rows))


def tools(key: str = "", page: int = 0):
    search = key.startswith(PREVIEW_SEARCH_PREFIX)
    found = search_cards_from_key(key) if search else ()
    if not key or (key not in CATEGORIES and not found):
        groups = [btn(names[0], "catalog", k) for k, names in CATEGORIES.items()]
        rows = [groups[i:i+2] for i in range(0, len(groups), 2)]
        rows.append([home_button()])
        return ("<b>Рабочий стол › Инструменты</b>\n\n"
                "Выберите задачу или найдите инструмент через @MEXAHI3MBOT прямо в строке сообщения.",
                markup(rows))
    selection, page, more = preview_page(
        found if search else tuple(c for c in CARDS if c.category == key), page)
    title = "Результаты поиска" if search else CATEGORIES[key][0]
    rows = [[btn(c.title, "tool", c.key, 0 if search else page)] for c in selection]
    arrows = []
    if page:
        arrows.append(btn("← Назад", "catalog", key, page - 1))
    if more:
        arrows.append(btn("Далее →", "catalog", key, page + 1))
    if arrows:
        rows.append(arrows)
    rows.append([btn("Все разделы", "catalog"), home_button()])
    return f"<b>Инструменты › {escape(title)}</b>", markup(rows)


def tool(key: str, page: int):
    card = BY_CARD_KEY.get(key)
    if not card:
        return tools()
    if card.key in {"dashboard", "jobs"}:
        primary = (btn("Открыть сводку", "stats") if card.key == "dashboard"
                   else btn("Открыть мои операции", "ops"))
    elif card.key == "guard":
        primary = native("Открыть модератор", GuardCb(action="menu"))
    elif card.key == "plans":
        primary = native("Сравнить тарифы", SubCb(action="menu"))
    elif card.key == "accounts":
        primary = native("Мои аккаунты", AccCb(action="menu"))
    elif card.key == "channel_list":
        primary = native("Мои каналы", ChanCb(action="menu"))
    elif card.key == "operations":
        primary = app_button("Открыть Рабочий центр", "workcenter")
    else:
        primary = app_button(card.main_label, card.route or "")
    rows = ([[primary]] if primary else [])
    rows += [[btn("↗ Предпросмотр для публикации", "card_share", card.key, page)],
             [btn("← " + CATEGORIES[card.category][0], "catalog", card.category, page), home_button()]]
    return (f"<b>{escape(card.title)}</b>\n\n{escape(card.summary)}"
            + ("\n\nMini App сейчас недоступен." if primary is None else ""), markup(rows))


async def read_stats(pool, user_id: int):
    return await pool.fetchrow(
        """SELECT count(*) FILTER (WHERE status='running') AS running,
                  count(*) FILTER (WHERE status IN ('pending','scheduled')) AS waiting,
                  count(*) FILTER (WHERE status IN ('paused','waiting_approval')) AS attention,
                  count(*) FILTER (WHERE status='done'
                       AND finished_at > now() - interval '24 hours') AS done,
                  count(*) FILTER (WHERE status IN ('partial','failed')
                       AND finished_at > now() - interval '24 hours') AS issues
           FROM operation_queue
          WHERE owner_id=$1 AND (status IN ('running','pending','scheduled','paused','waiting_approval')
                                 OR finished_at > now() - interval '24 hours')""",
        user_id,
    )


async def recent_ops(pool, user_id: int, before: int | None = None):
    return await pool.fetch(
        """SELECT id, op_type, status, label FROM operation_queue
         WHERE owner_id=$1 AND ($2::integer IS NULL OR id<$2)
         ORDER BY id DESC LIMIT 7""", user_id, before,
    )


async def one_op(pool, user_id: int, operation_id: int):
    return await pool.fetchrow(
        """SELECT id, op_type, status, label, done_items, total_items
             FROM operation_queue WHERE owner_id=$1 AND id=$2""", user_id, operation_id,
    )


def _caption(row) -> str:
    return str(row["label"] or row["op_type"] or "Операция").strip()[:48]


def stats_panel(row):
    return ("<b>Сводка операций</b>\n\n"
            f"В работе: <b>{int(row['running'])}</b> · В очереди: <b>{int(row['waiting'])}</b>\n"
            f"На паузе или ждут решения: <b>{int(row['attention'])}</b>\n\n"
            f"За 24 часа: завершено <b>{int(row['done'])}</b>, частично или с ошибкой <b>{int(row['issues'])}</b>.",
            markup([[btn("Мои операции", "ops"), btn("Обновить", "stats")], [home_button()]]))


def operations_panel(records, *, older: bool = False):
    rows = [[btn(f"{op_status.icon(r['status'])} #{r['id']} · {_caption(r)}", "detail", str(r["id"]))]
            for r in records[:6]]
    paging = []
    if len(records) > 6:
        paging.append(btn("Раньше →", "ops", str(records[5]["id"])))
    if older or paging:
        paging.append(btn("Последние", "ops"))
    if paging:
        rows.append(paging)
    rows.append([btn("Сводка", "stats"), home_button()])
    return ("<b>Мои операции</b>\n\n"
            + ("Выберите операцию, чтобы увидеть её состояние и прогресс."
               if records else "На этой странице операций нет."), markup(rows))


def detail_panel(row):
    rows = [[btn("← К операциям", "ops"), home_button()]]
    if not row:
        return "Операция не найдена или недоступна этому аккаунту.", markup(rows)
    s = row["status"]
    total, done = int(row["total_items"] or 0), int(row["done_items"] or 0)
    count = f"\nОбработано: <b>{done} из {total}</b>." if total else ""
    return (f"<b>#{int(row['id'])} · {escape(_caption(row))}</b>\n\n"
            f"{op_status.icon(s)} {escape(op_status.label(s)[:50])}.{count}",
            markup([[btn("Обновить", "detail", str(row["id"]))], *rows]))


def _id(value):
    if value.isascii() and value.isdecimal() and 0 < len(value) <= 10:
        n = int(value)
        return n if 1 <= n <= 2_147_483_647 else None
    return None


def private(chat, user) -> bool:
    return bool(user and chat and chat.type == "private" and chat.id == user.id)


async def open_workspace(message: Message, start: str = "") -> None:
    if not private(message.chat, message.from_user):
        return
    nav = start.removeprefix(WORKSPACE_PREFIX)
    if nav.startswith(PREVIEW_CARD_PREFIX):
        text, buttons = tool(nav.removeprefix(PREVIEW_CARD_PREFIX), 0)
    elif nav.startswith(PREVIEW_SEARCH_PREFIX):
        text, buttons = tools(nav)
    elif nav.startswith(PREVIEW_CATEGORY_PREFIX):
        text, buttons = tools(nav.removeprefix(PREVIEW_CATEGORY_PREFIX))
    else:
        text, buttons = home()
    await message.answer(text, reply_markup=buttons, parse_mode="HTML")


@router.message(Command("work"), F.chat.type == "private")
async def cmd_work(message: Message) -> None:
    await open_workspace(message)


@router.callback_query(WorkspaceCb.filter(), F.message.chat.type == "private")
async def workspace_callback(callback: CallbackQuery, callback_data: WorkspaceCb, pool: asyncpg.Pool):
    if not callback.message or not private(callback.message.chat, callback.from_user):
        await callback.answer()
        return
    await callback.answer()
    uid = callback.from_user.id
    v, k, p = callback_data.view, callback_data.key, callback_data.page
    try:
        if v == "catalog":
            text, buttons = tools(k, p)
        elif v == "tool":
            text, buttons = tool(k, p)
        elif v == "stats":
            text, buttons = stats_panel(await asyncio.wait_for(read_stats(pool, uid), 4))
        elif v == "ops":
            before = _id(k)
            records = await asyncio.wait_for(recent_ops(pool, uid, before), 4)
            text, buttons = operations_panel(records, older=bool(before))
        elif v == "detail":
            op_id = _id(k)
            text, buttons = detail_panel(await asyncio.wait_for(one_op(pool, uid, op_id), 4) if op_id else None)
        elif v == "share":
            from bot.handlers.share_cards import preview_catalog
            text, buttons = preview_catalog()
        elif v == "card_share" and k in BY_CARD_KEY:
            from bot.handlers.share_cards import preview_card
            text, buttons = preview_card(BY_CARD_KEY[k], uid, p)
        else:
            text, buttons = home()
    except Exception as exc:
        log.warning("workspace panel %s unavailable: %s", v, type(exc).__name__)
        retry = [btn("Повторить", v, k, p)] if v in {"stats", "ops", "detail"} else []
        text, buttons = "Не удалось загрузить этот экран. Данные не изменены.", markup([retry, [home_button()]] if retry else [[home_button()]])
    try:
        await callback.message.edit_text(text, reply_markup=buttons, parse_mode="HTML")
    except TelegramBadRequest as exc:
        if "message is not modified" not in exc.message.lower():
            raise
