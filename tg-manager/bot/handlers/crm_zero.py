"""Нулевой запуск CRM: владелец присылает боту result.json экспорта Telegram.

Разбор и правила — services/crm_zero_launch. Срабатывает только на файл с
именем result.json и только вне других пошаговых сценариев (StateFilter(None)).
"""
import io
import json
import logging
from datetime import datetime, timezone

import asyncpg
from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.types import InlineKeyboardButton, Message

router = Router()
log = logging.getLogger(__name__)


def _kb(rows=None):
    """«Открыть CRM», а без адреса мини-аппа — «Отменить» в меню: у каждого
    ответа есть выход."""
    from aiogram.types import InlineKeyboardMarkup, WebAppInfo
    try:
        from config import MINI_APP_URL
        from bot.handlers.botmother_menu import _valid_mini_app_url
        url = _valid_mini_app_url((MINI_APP_URL or "").split("#")[0])
        if url:
            return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
                text="💼 Открыть CRM", web_app=WebAppInfo(url=url + "#crm"))]] + (rows or []))
    except Exception:
        log.debug("crm_zero: кнопка CRM недоступна", exc_info=True)
    from bot.utils.op_helpers import cancel_kb
    return cancel_kb()


@router.message(StateFilter(None), F.document.file_name == "result.json")
async def crm_zero_launch_file(message: Message, pool: asyncpg.Pool) -> None:
    from services import crm_zero_launch as Z

    doc = message.document
    if (doc.file_size or 0) > Z.MAX_BYTES:
        await message.answer("Файл больше 20 МБ, бот не может его скачать. Выгрузите чаты за меньший "
                             "период или только «Личные чаты» без медиа.", reply_markup=_kb())
        return
    await message.answer("Разбираю переписки, это займёт до минуты…")
    try:
        buf = io.BytesIO()
        await message.bot.download(doc, destination=buf)
        data = json.loads(buf.getvalue().decode("utf-8"))
        chats = Z.parse(data, message.from_user.id, datetime.now(timezone.utc))
    except Z.BadExport as bad:
        await message.answer("⚠️ " + bad.reason, reply_markup=_kb())
        return
    except Exception:
        log.exception("crm_zero_launch: файл не разобран uid=%s", message.from_user.id)
        await message.answer("⚠️ Не получилось прочитать файл. Нужен result.json в формате JSON "
                             "из Telegram Desktop → Настройки → Продвинутые → Экспорт данных.", reply_markup=_kb())
        return
    try:
        await Z.store(pool, message.from_user.id, chats)
    except Exception:
        log.exception("crm_zero_launch: не записано uid=%s", message.from_user.id)
        await message.answer("⚠️ Не получилось сохранить переписки, попробуйте ещё раз.", reply_markup=_kb())
        return
    await message.answer(Z.report_text(Z.missed(chats, datetime.now(timezone.utc))), parse_mode="HTML",
                         reply_markup=_kb([[InlineKeyboardButton(text="💸 Ответить каждому", callback_data="fm:o")]]))
