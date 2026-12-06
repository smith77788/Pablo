"""Public, editorial Telegram inline cards. A user chooses whether to send one."""
from dataclasses import dataclass
from html import escape

from aiogram import Bot, Router
from aiogram.types import (
    InlineKeyboardButton, InlineKeyboardMarkup, InlineQuery,
    InlineQueryResultArticle, InputTextMessageContent, LinkPreviewOptions,
)

router = Router(name="public_share_cards")
BOT_USERNAME = "MEXAHI3MBOT"
BOT_URL = f"https://t.me/{BOT_USERNAME}"
CHANNEL_URL = "https://t.me/Infragram_Info"


@dataclass(frozen=True)
class Card:
    key: str
    title: str
    summary: str
    body: str
    search: str
    main_label: str = "Открыть Mini App"
    start: str = "share_app"


CARDS = (
    Card("app", "⚡ Infragram: рабочее место в Telegram",
         "Один вход в ботов, каналы и операции",
         "Ведёте Telegram-канал или работаете с ботами? Откройте Mini App, выберите "
         "один свой ресурс и посмотрите, какие инструменты доступны вам.",
         "главная обзор приложение app overview bots каналы infragram"),
    Card("first", "🧭 Быстрый старт: один ресурс",
         "Три шага после первого входа",
         "1. Откройте Mini App.\n2. В «Ботах» или «Каналах» выберите один свой ресурс.\n"
         "3. После пробного действия проверьте его статус в «Операциях».",
         "быстрый старт начать обучение инструкция guide start first операции"),
    Card("plans", "💳 Тарифы Infragram",
         "Сравните возможности перед выбором",
         "Сначала проверьте свой сценарий в Mini App. Когда понадобятся дополнительные "
         "возможности, откройте меню тарифов и сравните доступные условия.",
         "тариф тарифы планы подписка стоимость plans pricing subscription",
         "Сравнить тарифы", "share_plans"),
)


def _terms(text: str) -> list[str]:
    return "".join(ch if ch.isalnum() else " " for ch in text[:256].casefold()).split()


def find_cards(query: str) -> tuple[Card, ...]:
    terms = _terms(query)
    if not terms:
        return CARDS if not query.strip() else ()
    return tuple(
        card for card in CARDS
        if all(any(word.startswith(term) for word in _terms(card.search))
               for term in terms)
    )


def make_result(card: Card) -> InlineQueryResultArticle:
    return InlineQueryResultArticle(
        id=f"infragram-public-v1-{card.key}",
        title=card.title,
        description=card.summary,
        input_message_content=InputTextMessageContent(
            message_text=f"<b>{escape(card.title)}</b>\n\n{escape(card.body)}",
            parse_mode="HTML",
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        ),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=card.main_label, url=f"{BOT_URL}?start={card.start}")],
            [InlineKeyboardButton(text="Канал и инструкции", url=CHANNEL_URL)],
            [InlineKeyboardButton(text="Поделиться карточкой", switch_inline_query="")],
        ]),
    )


@router.inline_query()
async def public_share_cards(query: InlineQuery, bot: Bot) -> None:
    # The dispatcher is shared by mirrors. Brand cards belong to the main bot only.
    me = await bot.me()
    results = ([make_result(card) for card in find_cards(query.query)]
               if (me.username or "").casefold() == BOT_USERNAME.casefold() else [])
    # Even a cached default catalog must not bypass the dispatcher's account checks.
    await query.answer(results, cache_time=45, is_personal=True)
