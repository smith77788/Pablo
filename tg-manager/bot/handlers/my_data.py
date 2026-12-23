"""Мои данные: выгрузка (/my_data) и удаление (/delete_my_data) по запросу.

Требование 152-ФЗ и GDPR: человек может получить свои данные и потребовать их
удаления. Логика — services/owner_data.py; здесь только вход и подтверждение.

Удаление необратимо, поэтому в два шага и без состояния в памяти процесса:
первый вызов объясняет последствия, второй — `/delete_my_data ПОДТВЕРЖДАЮ`.
"""
from __future__ import annotations

import logging

import asyncpg

from bot.utils import danger_gate
from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import BufferedInputFile, Message

from bot.utils.op_helpers import terminal_kb
from services import owner_data

log = logging.getLogger(__name__)
router = Router()

CONFIRM_WORD = "ПОДТВЕРЖДАЮ"


def _private_owner_id(message: Message) -> int | None:
    sender = message.from_user
    if sender and not getattr(sender, "is_bot", False) and message.chat.type == "private":
        if sender.id > 0 and message.chat.id == sender.id:
            return sender.id
    return None


_EXPORT_FALLBACK = "Вы можете попробовать ещё раз или открыть Mini App: Настройки → Мои данные."


async def _export_failure(message: Message, notice: str) -> None:
    try:
        await message.answer(f"❌ {notice}\n{_EXPORT_FALLBACK}", reply_markup=terminal_kb())
    except Exception as exc:
        log.warning("my_data: не доставлено уведомление (тип=%s)", type(exc).__name__)


@router.message(Command("my_data"), F.chat.type == "private")
async def cmd_my_data(message: Message, pool: asyncpg.Pool) -> None:
    uid = _private_owner_id(message)
    if uid is None:
        return
    try:
        await message.answer("📦 Собираю ваши данные…")
    except Exception as exc:
        log.warning("my_data: не доставлено уведомление о начале (тип=%s)", type(exc).__name__)
    try:
        blob, counts = await owner_data.export_owner_data(pool, uid)
    except Exception as exc:
        # Database errors can embed personal row values. Do not log their text.
        log.warning("my_data: не собрана выгрузка (тип=%s)", type(exc).__name__)
        await _export_failure(message, "Не получилось собрать выгрузку.")
        return

    total = sum(counts.values())
    try:
        await message.answer_document(
            BufferedInputFile(blob, filename="infragram_my_data.zip"),
            caption=(f"Ваши данные: {len(counts)} разделов, {total} записей.\n"
                     "Архив содержит личные данные. Храните его в закрытом месте."),
            reply_markup=terminal_kb())
    except Exception as exc:
        # A lost acknowledgement is not proof that the document wasn't sent.
        # No automatic retry: keep one delivery attempt per explicit request.
        log.warning("my_data: не подтверждена отправка архива (тип=%s)", type(exc).__name__)
        await _export_failure(message, "Не удалось подтвердить отправку архива. Сначала проверьте чат.")


@router.message(Command("delete_my_data"), F.chat.type == "private")
async def cmd_delete_my_data(message: Message, command: CommandObject,
                             pool: asyncpg.Pool) -> None:
    uid = _private_owner_id(message)
    if uid is None:
        return
    if (command.args or "").strip() != CONFIRM_WORD:
        await message.answer(
            "⚠️ <b>Удаление всех ваших данных</b>\n\n"
            "Будут удалены аккаунты и их сессии, каналы, боты, прокси, аудитории, "
            "контакты, рассылки, сценарии и история операций. Вернуть их будет "
            "нельзя.\n\n"
            "Останутся только платежи, подписки и журнал админ-действий: их "
            "хранения требует учёт. Имя в профиле будет стёрто.\n\n"
            "Сначала можно забрать копию: /my_data\n\n"
            f"Чтобы удалить, отправьте: <code>/delete_my_data {CONFIRM_WORD}</code>",
            parse_mode="HTML", reply_markup=terminal_kb())
        return
    if await danger_gate.refused(pool, uid, message):
        return
    try:
        res = await owner_data.delete_owner_data(pool, uid)
    except owner_data.OwnerDataDeleteError:
        log.warning("delete_my_data: транзакция отменена")
        await message.answer(
            "❌ Удалить не получилось, ничего не изменено. Мы уже видим ошибку; "
            "напишите в поддержку, если повторная попытка не поможет.",
            reply_markup=terminal_kb())
        return
    except Exception as exc:
        log.warning("delete_my_data: не подтверждён результат (тип=%s)", type(exc).__name__)
        await message.answer(
            "❌ Не удалось подтвердить удаление. Проверьте состояние данных перед повтором.",
            reply_markup=terminal_kb())
        return
    rows = sum(res["deleted"].values())
    danger_gate.done(pool, uid, "data_delete", f"строк удалено: {rows}")
    await message.answer(f"✅ Удалено записей: {rows}. Ваши данные стёрты.",
                         reply_markup=terminal_kb())
