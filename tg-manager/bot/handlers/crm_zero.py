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
from aiogram.types import Message

router = Router()
log = logging.getLogger(__name__)


@router.message(StateFilter(None), F.document.file_name == "result.json")
async def crm_zero_launch_file(message: Message, pool: asyncpg.Pool) -> None:
    from services import crm_zero_launch as Z

    doc = message.document
    if (doc.file_size or 0) > Z.MAX_BYTES:
        await message.answer("Файл больше 20 МБ, бот не может его скачать. Выгрузите чаты за меньший "
                             "период или только «Личные чаты» без медиа.")
        return
    await message.answer("Разбираю переписки, это займёт до минуты…")
    try:
        buf = io.BytesIO()
        await message.bot.download(doc, destination=buf)
        data = json.loads(buf.getvalue().decode("utf-8"))
        chats = Z.parse(data, message.from_user.id, datetime.now(timezone.utc))
    except ValueError as e:
        await message.answer(f"⚠️ {e}")
        return
    except Exception:
        log.exception("crm_zero_launch: файл не разобран uid=%s", message.from_user.id)
        await message.answer("⚠️ Не получилось прочитать файл. Нужен result.json в формате JSON "
                             "из Telegram Desktop → Настройки → Продвинутые → Экспорт данных.")
        return
    try:
        await Z.store(pool, message.from_user.id, chats)
    except Exception:
        log.exception("crm_zero_launch: не записано uid=%s", message.from_user.id)
        await message.answer("⚠️ Не получилось сохранить переписки, попробуйте ещё раз.")
        return
    await message.answer(Z.report_text(Z.missed(chats, datetime.now(timezone.utc))), parse_mode="HTML")
