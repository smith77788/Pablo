"""Меню разделов Infragram в боте: каждая кнопка открывает Mini App сразу на
своём разделе.

Кнопка «Разделы Infragram · через бота» в строке сообщения открывает бота с
параметром share_ops. Раньше бот отвечал на него общим «Открыть приложение»,
и Mini App открывалась на главной (23.12, жалоба владельца).
"""
from __future__ import annotations

from services.task_sections import SECTIONS

TEXT = "<b>🎛 Разделы Infragram</b>\n\nВыберите раздел — Mini App откроется сразу на нём."


def rows(url: str) -> list[list[dict]]:
    """Кнопки разделов (section:<key> — тот же диплинк, что у плиток
    «Разделы»), плюс «Операции». Маршрут и в ?open=, и в # (app_links). ЧИСТАЯ."""
    from services.app_links import app_route
    buttons = [{"text": f"{s.emoji} {s.title}", "url": app_route(url, f"section:{s.key}")}
               for s in SECTIONS if not s.hidden_by_default]
    buttons.append({"text": "🎛 Операции", "url": app_route(url, "operation")})
    return [buttons[i:i + 2] for i in range(0, len(buttons), 2)]


async def open_menu(message, entry_url, fallback) -> None:
    """Прислать меню разделов. Без адреса Mini App — `fallback(message)`.

    `entry_url` — проверка адреса из bot.handlers.start (_app_entry_url):
    передаётся, а не импортируется, чтобы сервис не зависел от хендлера."""
    from config import MINI_APP_URL

    url = entry_url(MINI_APP_URL)
    if not url:
        await fallback(message)
        return
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

    kb = [[InlineKeyboardButton(text=b["text"], web_app=WebAppInfo(url=b["url"]))
           for b in row] for row in rows(url)]
    await message.answer(TEXT, parse_mode="HTML",
                         reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
