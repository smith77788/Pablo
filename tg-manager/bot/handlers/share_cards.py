"""Public, editorial Telegram inline cards. A user chooses whether to send one."""
from services.app_links import app_route
import asyncio
import logging
import os
import re
from html import escape

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters.callback_data import CallbackData
from aiogram.types import (
    CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, InlineQuery,
    InlineQueryResultArticle, InlineQueryResultsButton, InputTextMessageContent, LinkPreviewOptions,
    Message,
)

from services.channel_editorial import POSTS
from services.inline_catalog import (
    BY_CARD_KEY, CARDS, CATEGORIES, SHARE_START_PARAMS, Card, PREVIEW_CARD_PREFIX,
    PREVIEW_CATEGORY_PREFIX, PREVIEW_SEARCH_PREFIX, find_cards, preview_page, preview_start,
    PublishPreviews, search_cards_from_key, search_selection, workspace_start,
)

router = Router(name="public_share_cards")
log = logging.getLogger(__name__)
BOT_USERNAME = "MEXAHI3MBOT"
BOT_URL = f"https://t.me/{BOT_USERNAME}"
CHANNEL_URL = "https://t.me/Infragram_Info"
INLINE_PLACEHOLDER = "Карточки Infragram"
_publish_previews = PublishPreviews()


def card_text(card: Card) -> str:
    post = POSTS.get(card.key)
    if not post:
        return f"<b>{escape(card.title)}</b>\n\n{escape(card.body)}"
    return (
        f"<i>{escape(post.series)}</i>\n\n"
        f"<b>{escape(post.headline)}</b>\n\n"
        f"{escape(post.lead)}\n\n"
        f"<blockquote><b>{escape(post.quote_title)}</b>\n{escape(post.quote)}</blockquote>\n\n"
        f"{escape(post.takeaway)}"
    )


def make_result(card: Card) -> InlineQueryResultArticle:
    post = POSTS.get(card.key)
    button_url = f"{BOT_URL}?start={card.start}"
    keyboard = [[InlineKeyboardButton(text=post.cta, url=button_url, style="primary")]] if post else [
        [InlineKeyboardButton(text=card.main_label, url=button_url)],
        [InlineKeyboardButton(text="Канал и инструкции", url=CHANNEL_URL)],
        [InlineKeyboardButton(text="Ещё из раздела «" + CATEGORIES[card.category][0] + "»",
                              switch_inline_query_current_chat="#" + card.category)],
        [InlineKeyboardButton(text="Поделиться карточкой", switch_inline_query="id:" + card.key)],
    ]
    return InlineQueryResultArticle(
        id=f"infragram-public-v1-{card.key}",
        title=card.title,
        description=card.summary,
        input_message_content=InputTextMessageContent(
            message_text=card_text(card),
            parse_mode="HTML",
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        ),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=keyboard),
    )


class CardPreviewCb(CallbackData, prefix="igpv"):
    action: str
    key: str = ""
    page: int = 0


def _selector(label: str, action: str, key: str = "", page: int = 0, *, style: str | None = None):
    return InlineKeyboardButton(text=label, callback_data=CardPreviewCb(
        action=action, key=key, page=page,
    ).pack(), style=style)


def preview_catalog(key: str = "", page: int = 0) -> tuple[str, InlineKeyboardMarkup]:
    searching = key.startswith(PREVIEW_SEARCH_PREFIX)
    matches = search_cards_from_key(key) if searching else ()
    if (searching and not matches) or (key and not searching and key not in CATEGORIES):
        key, page = "", 0
    if not key:
        groups = [_selector(names[0], "list", k) for k, names in CATEGORIES.items()]
        rows = [groups[i:i+2] for i in range(0, len(groups), 2)]
        from bot.handlers.inline_workspace import home_button
        rows.append([home_button()])
        return (f"<b>Карточки для публикации · {len(CARDS)}</b>\n"
                "Выберите раздел, затем карточку. До подтверждения публикации пост не отправляется.",
                InlineKeyboardMarkup(inline_keyboard=rows))
    entries = matches if searching else tuple(c for c in CARDS if c.category == key)
    selection, page, more = preview_page(entries, page)
    rows = [[_selector(c.title, "card_s" if searching else "card", f"{key}.{i}" if searching else c.key,
                       page)] for i, c in enumerate(selection)]
    arrows = []
    if page:
        arrows.append(_selector("← Назад", "list", key, page - 1))
    if more:
        arrows.append(_selector("Далее →", "list", key, page + 1))
    if arrows:
        rows.append(arrows)
    rows.append([_selector("Все категории", "list")])
    title = "Результаты поиска" if searching else CATEGORIES[key][0]
    return f"<b>{escape(title)}</b> · {len(entries)} карточек", InlineKeyboardMarkup(
        inline_keyboard=rows)


def preview_card(card: Card, user_id: int, page: int = 0, *,
                 search_key: str = "") -> tuple[str, InlineKeyboardMarkup]:
    # Exact post text and button labels, not a stub or a second copy of the content.
    sent = make_result(card)
    body = f"<b>Предпросмотр · в чат ещё ничего не отправлено</b>\n\n{card_text(card)}"
    # Render the same keyboard layout, but keep its original actions inert here.
    rows = [[_selector(button.text, "inspect", style=button.style) for button in row]
            for row in sent.reply_markup.inline_keyboard]
    return body, InlineKeyboardMarkup(inline_keyboard=rows + [
        [InlineKeyboardButton(text="Выбрать чат для публикации",
                              switch_inline_query=_publish_previews.issue(user_id, card))],
        [InlineKeyboardButton(text="Открыть для себя", url=f"{BOT_URL}?start={card.start}")],
        [_selector("← К результатам" if search_key else "← К разделу", "list",
                   search_key or card.category, page),
         _selector("Все категории", "list")],
    ])


async def open_card_preview(message: Message, start: str) -> None:
    if message.chat.type != "private":
        return
    card = BY_CARD_KEY.get(start.removeprefix(PREVIEW_CARD_PREFIX)) if start.startswith(PREVIEW_CARD_PREFIX) else None
    key = start.removeprefix(PREVIEW_CATEGORY_PREFIX) if start.startswith(PREVIEW_CATEGORY_PREFIX) else ""
    if start.startswith(PREVIEW_SEARCH_PREFIX):
        key = start
    text, markup = preview_card(card, message.from_user.id) if card else preview_catalog(key)
    await message.answer(text, parse_mode="HTML", reply_markup=markup)


@router.callback_query(CardPreviewCb.filter(), F.message.chat.type == "private")
async def browse_card_preview(callback: CallbackQuery, callback_data: CardPreviewCb) -> None:
    if callback_data.action == "inspect":
        await callback.answer("Это предпросмотр. Кнопка заработает в опубликованном посте.")
        return
    await callback.answer()
    card = BY_CARD_KEY.get(callback_data.key) if callback_data.action == "card" else None
    key = callback_data.key if callback_data.action == "list" else ""
    search_key = ""
    if callback_data.action == "card_s":
        card, search_key = search_selection(callback_data.key, callback_data.page)
    text, markup = (preview_card(card, callback.from_user.id, callback_data.page, search_key=search_key)
                    if card else preview_catalog(key, callback_data.page))
    try:
        await callback.message.edit_text(text, parse_mode="HTML", reply_markup=markup)
    except TelegramBadRequest as exc:
        if "message is not modified" not in exc.message.lower():
            raise


async def ensure_public_inline(bot: Bot) -> None:
    """Enable these public results for the primary bot, not mirror identities.

    Only portable inline settings are sent. Existing settings in Telegram are
    left intact when inline is already enabled; opting out skips reconciliation.
    Called as a bounded background startup task, never as an HTTP readiness check.
    """
    if os.getenv("INFRAGRAM_AUTO_INLINE", "1").lower() in {"0", "false", "off"}:
        return
    try:
        async with asyncio.timeout(12):
            me = await bot.get_me()
            if (me.username or "").casefold() != BOT_USERNAME.casefold():
                return
            if me.supports_inline_queries:
                log.info("Infragram inline catalog already enabled")
                return
            await bot.set_my_settings(
                supports_inline_queries=True,
                inline_query_placeholder=INLINE_PLACEHOLDER,
                needs_inline_query_location=False,
            )
            if not (await bot.get_me()).supports_inline_queries:
                log.warning("Infragram inline activation not yet reflected by Telegram")
                return
            log.info("Infragram inline catalog enabled and verified")
    except TelegramBadRequest as exc:
        # Telegram's static validation detail is useful; never log the request,
        # URL, or token even if they were reflected in the upstream error.
        detail = re.sub(r"(?:https?://\S+|\b\d{5,}:[A-Za-z0-9_-]+)", "[redacted]", exc.message)
        log.warning("Infragram inline activation rejected: %s", " ".join(detail.split())[:140])
    except Exception as exc:
        log.warning("Infragram inline activation deferred: %s", type(exc).__name__)


def _crm_help_button() -> InlineQueryResultsButton:
    from services.crm_inline import HELP_START
    return InlineQueryResultsButton(text="Как пользоваться: 4 примера", start_parameter=HELP_START)


def _crm_app_button() -> InlineQueryResultsButton | None:
    """В своём чате с ботом — кнопка над результатами сразу в мини-апп (CRM → «Сегодня»)."""
    from aiogram.types import WebAppInfo
    from bot.handlers.start import _app_entry_url
    from config import MINI_APP_URL
    url = _app_entry_url(MINI_APP_URL)
    return InlineQueryResultsButton(text="📱 Открыть CRM", web_app=WebAppInfo(url=app_route(url, "obj:crm.today"))) if url else None


@router.inline_query()
async def public_share_cards(query: InlineQuery, bot: Bot, pool=None) -> None:
    # The dispatcher is shared by mirrors. Brand cards belong to the main bot only.
    me = await bot.me()
    primary = (me.username or "").casefold() == BOT_USERNAME.casefold()
    if not primary or query.offset:
        await query.answer([], cache_time=15, is_personal=True)
        return
    card = _publish_previews.select(query.from_user.id, query.query)
    if card:
        # This query is generated only by the distinct Publish button. Native
        # Telegram still requires a separate selection in the chosen chat.
        await query.answer([make_result(card)], cache_time=0, is_personal=True)
        return
    if query.query.startswith(PublishPreviews.prefix):
        await query.answer([], cache_time=0, is_personal=True, button=InlineQueryResultsButton(
            text="Откройте предпросмотр заново", start_parameter=preview_start(""),
        ))
        return
    if query.query.startswith(("g-", "p-")) and pool is not None:
        # Живая карточка компании или товара (services/sales_group, sales_showcase): её отправляет покупатель,
        # у которого своей CRM нет, поэтому раньше всех остальных строк.
        from bot.handlers import sales_group_card
        await query.answer(await sales_group_card.results(pool, query.query, me.username or BOT_USERNAME),
                           cache_time=0, is_personal=True)
        return
    if pool is not None and query.query.startswith("shop-"):
        # Пост с кнопкой магазина (services/sales_shop): уходит и в канал.
        from bot.handlers.inline_crm import to_result
        from services import sales_shop
        art = await sales_shop.inline_article(pool, query.query)
        await query.answer([to_result(art, "")] if art else [], cache_time=0, is_personal=True)
        return
    if pool is not None:
        # «тихо …», «если …», «тайно» (services/sales_secret): круг запускает любой человек.
        from bot.handlers import sales_secret
        secret = await sales_secret.results(pool, query.from_user.id, query.query)
        if secret is not None:
            await query.answer(secret, cache_time=0, is_personal=True, button=None if secret else
                               InlineQueryResultsButton(text=sales_secret.hint(query.query)[:64], start_parameter="secret"))
            return
    explicitly_sharing = query.query.casefold().startswith("id:")
    crm_results = []
    if not explicitly_sharing and pool is not None:
        # CRM прямо в переписке (services/crm_inline): договорённость, товар,
        # адрес — первыми; в своём чате с ботом — поиск клиентов.
        from bot.handlers import inline_crm
        try:
            crm_results = await inline_crm.build_results(pool, query.from_user.id, query.query,
                                                         query.chat_type, me.username or BOT_USERNAME)
        except Exception as exc:
            log.warning("inline crm results unavailable: %s", type(exc).__name__)
            crm_results = []
    if not explicitly_sharing and pool is not None and query.query.strip():
        # Покупки из любого чата: товары продавцов сети, включивших показ в поиске.
        from services import net_search
        try:
            crm_results = crm_results + await net_search.inline_results(pool, query.query)
        except Exception as exc:
            log.warning("inline net search unavailable: %s", type(exc).__name__)
    if not explicitly_sharing and pool is not None:
        # Операционный пульт: живой список своих операций, флота и действий
        # флотом. Не собрался (база, таймаут) — прежний ответ ниже, без пульта.
        from bot.handlers import inline_panel
        try:
            results = await inline_panel.build_results(pool, query.from_user.id, query.query,
                                                       query.chat_type)
        except Exception as exc:
            log.warning("inline panel results unavailable: %s", type(exc).__name__)
            results = None
        if results is not None:
            merged = (crm_results + list(results))[:50]
            button = inline_panel.results_button(query.query)
            if crm_results:
                button = (_crm_help_button() if query.chat_type != "sender"
                          else (_crm_app_button() or button))
            await query.answer(merged, cache_time=0, is_personal=True, button=button)
            return
    if crm_results:
        await query.answer(crm_results[:50], cache_time=0, is_personal=True,
                           button=(_crm_help_button() if query.chat_type != "sender"
                                   else (_crm_app_button() or _crm_help_button())))
        return
    await query.answer([], cache_time=0, is_personal=True, button=InlineQueryResultsButton(
        text=("Предпросмотр карточки" if explicitly_sharing
              else ("Открыть рабочий стол" if find_cards(query.query) or not query.query.strip()
                    else "Нет совпадений · рабочий стол")),
        start_parameter=preview_start(query.query) if explicitly_sharing else workspace_start(query.query),
    ))


from bot.handlers.inline_workspace import router as workspace_router  # noqa: E402
from bot.handlers.inline_panel import router as panel_router  # noqa: E402
router.include_router(workspace_router)
router.include_router(panel_router)
