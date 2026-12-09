"""Private, read-only Telegram workbench. No posting or queue mutations here."""
import asyncio
import logging
from datetime import datetime, timezone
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
    PREVIEW_SEARCH_PREFIX, WORKSPACE_PREFIX, preview_page, search_cards_from_key, search_selection,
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
    rows = [[btn(c.title, "tool_s" if search else "tool", f"{key}.{i}" if search else c.key, page)]
            for i, c in enumerate(selection)]
    arrows = []
    if page:
        arrows.append(btn("← Назад", "catalog", key, page - 1))
    if more:
        arrows.append(btn("Далее →", "catalog", key, page + 1))
    if arrows:
        rows.append(arrows)
    rows.append([btn("Все разделы", "catalog"), home_button()])
    return f"<b>Инструменты › {escape(title)}</b>", markup(rows)


def tool(key: str, page: int, *, search_key: str = "", choice: str = ""):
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
    rows += [[btn("↗ Предпросмотр для публикации", "share_s" if search_key else "card_share",
                  choice if search_key else card.key, page)],
             [btn("← К результатам" if search_key else "← " + CATEGORIES[card.category][0],
                  "catalog", search_key or card.category, page), home_button()]]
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


# The same status model is used by execution and display; no result is
# classified as a success merely because it is no longer running.
OPS_FILTERS = {
    "all": ("Все", None),
    "active": ("В работе", (op_status.RUNNING, op_status.PENDING, op_status.SCHEDULED)),
    "attention": ("Ждут решения", (op_status.PAUSED, op_status.WAITING_APPROVAL)),
    "issues": ("С ошибками", (op_status.PARTIAL, op_status.FAILED)),
    "done": ("Закрыты", (op_status.DONE, op_status.CANCELLED)),
}


async def recent_ops(pool, user_id: int, before: int | None = None, group: str = "all"):
    _, statuses = OPS_FILTERS.get(group, OPS_FILTERS["all"])
    return await pool.fetch(
        """SELECT id, op_type, status, label FROM operation_queue
         WHERE owner_id=$1 AND ($2::integer IS NULL OR id<$2)
           AND ($3::text[] IS NULL OR status=ANY($3::text[]))
         ORDER BY id DESC LIMIT 7""", user_id, before, list(statuses) if statuses else None,
    )


async def one_op(pool, user_id: int, operation_id: int):
    return await pool.fetchrow(
        """SELECT id, op_type, status, label, done_items, total_items,
                    scheduled_for, requires_approval, approved_at, pause_requested, retry_count, max_retries
             FROM operation_queue WHERE owner_id=$1 AND id=$2""", user_id, operation_id,
    )


def _caption(row) -> str:
    return str(row["label"] or row["op_type"] or "Операция").strip()[:48]


def stats_panel(row):
    return ("<b>Сводка операций</b>\n\n"
            f"В работе: <b>{int(row['running'])}</b> · В очереди: <b>{int(row['waiting'])}</b>\n"
            f"На паузе или ждут решения: <b>{int(row['attention'])}</b>\n\n"
            f"За 24 часа: завершено <b>{int(row['done'])}</b>, частично или с ошибкой <b>{int(row['issues'])}</b>.",
            markup([[btn("Мои операции", "ops"), btn("Обновить", "stats")],
                    [btn("Ждут решения", "ops", "attention"),
                     btn("С ошибками", "ops", "issues")], [home_button()]]))


def ops_key(group: str, before: int | None = None) -> str:
    group = group if group in OPS_FILTERS else "all"
    return f"{group},{before}" if before else group


def parse_ops_key(key: str) -> tuple[str, int | None]:
    if not key:
        return "all", None
    group, sep, cursor = key.partition(",")
    if group in OPS_FILTERS:
        return group, _id(cursor) if sep else None
    return "all", _id(key)  # Old Telegram buttons used only the numeric cursor.


def parse_detail_key(key: str) -> tuple[int | None, str, int | None]:
    ident, sep, origin = key.partition(";")
    group, before = parse_ops_key(origin) if sep else ("all", None)
    return _id(ident), group, before


def operations_panel(records, *, group: str = "all", before: int | None = None):
    group = group if group in OPS_FILTERS else "all"
    filters = [btn(("● " if k == group else "") + label, "ops", ops_key(k),
                   style="primary" if k == group else None)
               for k, (label, _) in OPS_FILTERS.items()]
    rows = [filters[:2], filters[2:4], filters[4:]]
    rows.extend([btn(f"{op_status.icon(r['status'])} #{r['id']} · {_caption(r)}", "detail",
                     f"{r['id']};{ops_key(group, before)}")] for r in records[:6])
    paging = []
    if len(records) > 6:
        paging.append(btn("Раньше →", "ops", ops_key(group, records[5]["id"])))
    if before:
        paging.append(btn("К новым", "ops", ops_key(group)))
    if paging:
        rows.append(paging)
    rows.append([btn("Обновить", "ops", ops_key(group, before)), home_button()])
    name = OPS_FILTERS[group][0]
    body = ("Выберите операцию, чтобы увидеть её состояние и прогресс."
            if records else "На этой странице операций нет.")
    return f"<b>Мои операции › {escape(name)}</b>\n\n{body}", markup(rows)


def _status_hint(row) -> str:
    status = op_status.normalize(row["status"])
    get = row.get
    scheduled = get("scheduled_for")
    if status == op_status.WAITING_APPROVAL or (
        status == op_status.PENDING and get("requires_approval") and not get("approved_at")
    ):
        return "Операция не начнётся, пока её не подтвердят."
    if status == op_status.PAUSED or (status == op_status.RUNNING and get("pause_requested")):
        return ("Запрос на паузу ещё не применён."
                if status == op_status.RUNNING else "Операция приостановлена.")
    if status in {op_status.PENDING, op_status.SCHEDULED} and isinstance(scheduled, datetime):
        if scheduled.tzinfo:
            when = scheduled.astimezone(timezone.utc).strftime("%d.%m %H:%M UTC")
            return f"Запуск не раньше {when}."
    if status == op_status.PARTIAL:
        return "Обработана только часть целей. Проверьте результат перед повторным запуском."
    if status == op_status.FAILED:
        retries, max_retries = get("retry_count"), get("max_retries")
        if isinstance(retries, int) and isinstance(max_retries, int) and max_retries >= 0:
            return f"Автоповторы: {retries} из {max_retries}. Подробности доступны в Mini App."
        return "Подробности ошибки доступны в Mini App."
    if status == op_status.PENDING:
        return "Ожидает свободного исполнителя."
    return ""


def detail_panel(row, group: str = "all", before: int | None = None):
    origin = ops_key(group, before)
    rows = [[btn("← К операциям", "ops", origin), home_button()]]
    if not row:
        return "Операция не найдена или недоступна этому аккаунту.", markup(rows)
    s = row["status"]
    total, done = int(row["total_items"] or 0), int(row["done_items"] or 0)
    count = f"\nОбработано: <b>{done} из {total}</b>." if total else ""
    hint = _status_hint(row)
    if s in op_status.UNFINISHED:
        app = app_button("Открыть подробности", f"operation:{int(row['id'])}")
        if app:
            rows.insert(0, [app])
    label = op_status.LABELS.get(op_status.normalize(s), "состояние неизвестно")
    return (f"<b>#{int(row['id'])} · {escape(_caption(row))}</b>\n\n"
            f"{op_status.icon(s)} {escape(label)}.{count}"
            + (f"\n\n{escape(hint)}" if hint else ""),
            markup([[btn("Обновить", "detail", f"{row['id']};{origin}")], *rows]))


def _id(value):
    if value.isascii() and value.isdecimal() and 0 < len(value) <= 10:
        n = int(value)
        return n if 1 <= n <= 2_147_483_647 else None
    return None


def private(chat, user) -> bool:
    return bool(user and chat and chat.type == "private" and chat.id == user.id)


async def open_workspace(message: Message, start: str = "", pool=None) -> None:
    if not private(message.chat, message.from_user):
        return
    nav = start.removeprefix(WORKSPACE_PREFIX)
    # «Подробности» из пульта в чате: карточка операции в личке, где есть Mini App.
    op_id = _id(nav.removeprefix("op_")) if nav.startswith("op_") else None
    if op_id and pool is not None:
        try:
            row = await asyncio.wait_for(one_op(pool, message.from_user.id, op_id), 4)
        except Exception as exc:
            log.warning("workspace op deep link unavailable: %s", type(exc).__name__)
            row = None
        text, buttons = detail_panel(row)
    elif nav.startswith(PREVIEW_CARD_PREFIX):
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
        elif v in {"tool_s", "share_s"}:
            card, search_key = search_selection(k, p)
            if not card:
                text, buttons = tools()
            elif v == "tool_s":
                text, buttons = tool(card.key, p, search_key=search_key, choice=k)
            else:
                from bot.handlers.share_cards import preview_card
                text, buttons = preview_card(card, uid, p, search_key=search_key)
        elif v == "stats":
            text, buttons = stats_panel(await asyncio.wait_for(read_stats(pool, uid), 4))
        elif v == "ops":
            group, before = parse_ops_key(k)
            records = await asyncio.wait_for(recent_ops(pool, uid, before, group), 4)
            text, buttons = operations_panel(records, group=group, before=before)
        elif v == "detail":
            op_id, group, before = parse_detail_key(k)
            row = await asyncio.wait_for(one_op(pool, uid, op_id), 4) if op_id else None
            text, buttons = detail_panel(row, group, before)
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
