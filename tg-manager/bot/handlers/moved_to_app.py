"""Команды разделов, которые переехали в мини-апп целиком.

25.12.2026 бот упрощён: разделы, которые мини-апп закрывает полностью
(быстрый пост, разведка рекламы, Spintax, поиск по Telegram, проверка
ресурсов), из бота убраны. Старая команда, набранная по памяти или из
истории чата, не должна молчать: она отвечает дверью в нужный раздел
мини-аппа.
"""
from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

router = Router(name="moved_to_app")

# команда → (что это, маршрут мини-аппа из services/app_links.py)
MOVED: dict[str, tuple[str, str]] = {
    "post": ("✍️ Быстрый пост в каналы", "channels"),
    "ad_intel": ("🎯 Разведка рекламы", "section:overview"),
    "spin": ("🎲 Spintax", "section:messages"),
    "search": ("🔎 Поиск по Telegram", "section:channels"),
    "scan_resources": ("🛡 Проверка ресурсов", "section:channels"),
}


# По декоратору на команду: сторож функционального генома
# (deploy/scripts/functional_genome.py) видит команды по литералу Command("…").
@router.message(Command("post"))
@router.message(Command("ad_intel"))
@router.message(Command("spin"))
@router.message(Command("search"))
@router.message(Command("scan_resources"))
async def cmd_moved(message: Message) -> None:
    from bot.handlers.botmother_menu import _app_button

    cmd = (message.text or "").split(maxsplit=1)[0].lstrip("/").split("@", 1)[0].lower()
    title, route = MOVED.get(cmd, ("Этот раздел", "section:overview"))
    kb = InlineKeyboardBuilder()
    has_door = _app_button(kb, "🌐 Открыть в приложении", route)
    text = f"{title} теперь в приложении — там все настройки раздела."
    if not has_door:
        text += "\n\nПриложение сейчас недоступно: попробуйте позже или откройте /menu."
    await message.answer(text, reply_markup=kb.as_markup() if has_door else None)
