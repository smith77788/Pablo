"""Проверка заявки на вступление в личке: бот пишет человеку, тот жмёт «Я не бот», бот одобряет.

Зачем. В закрытом чате (вход по заявкам) под «Модератором чатов» с включённой
капчей бот раньше только присылал владельцу карточку «Одобрить / Отклонить», и
каждую заявку приходилось разбирать руками. Telegram разрешает боту-админу
первым написать человеку, подавшему заявку (поле `user_chat_id` заявки), — этим
и пользуемся: та же капча «Я не бот», только до входа и в личных сообщениях.

Как устроено:
  • Включается той же настройкой, что и капча новичков (`captcha` охраны чата):
    владелец уже сказал «проверять новичков».
  • Заявка → сообщение с кнопкой в личку → запись в `guard_captcha_pending`
    с действием `join_check` и дедлайном.
  • Нажал кнопку → заявка одобрена, в той же таблице остаётся короткая отметка
    `join_passed`, чтобы капча в самом чате не спросила его второй раз.
  • Не нажал до дедлайна → заявка отклонена, человеку сказано, что можно
    подать её снова (как «исключить» у капчи: вернуться можно).
  • Не удалось написать человеку (закрыта личка, нет поля) — заявка уходит
    владельцу на ручное решение, как раньше.
"""
from __future__ import annotations

import html
import logging
from typing import Any

from services import chat_guard as cg

log = logging.getLogger(__name__)

ACTION_JOIN = "join_check"
ACTION_PASSED = "join_passed"
MIN_TIMEOUT = 300           # в личку заглядывают не сразу: меньше 5 минут — несправедливо
PASSED_TTL = 600            # сколько помнить «уже проверен» до входа в чат


def enabled(settings: dict[str, Any] | None) -> bool:
    return bool((settings or {}).get("captcha"))


def timeout_for(settings: dict[str, Any] | None) -> int:
    try:
        t = int((settings or {}).get("captcha_timeout") or 0)
    except (TypeError, ValueError):
        t = 0
    return max(MIN_TIMEOUT, t)


def prompt_text(title: str, timeout: int) -> str:
    minutes = max(1, round(timeout / 60))
    return (f"👋 Вы подали заявку в «{html.escape(title or 'чат')}».\n\n"
            f"Подтвердите, что вы не бот, — нажмите кнопку ниже в течение {minutes} мин. "
            "После этого заявка будет одобрена автоматически.")


def _markup(chat_id: int):
    from aiogram.utils.keyboard import InlineKeyboardBuilder
    from bot.callbacks import JoinCheckCb

    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Я не бот", callback_data=JoinCheckCb(chat_id=int(chat_id)))
    return kb.as_markup()


async def record_leads(pool, owners: list[int], cjr: dict[str, Any]) -> None:
    """Записать заявителя во «Входящие» владельца, как это делало уведомление.

    Заявку, которую бот разобрал сам, владелец в личке не видит — но человек
    должен остаться в лидах (источник «подал заявку»), иначе статистика
    заявок чата и сам контакт пропадают."""
    from services import lead_desk

    chat = cjr.get("chat") or {}
    ident = lead_desk.ident_from_user(cjr.get("from"))
    if not ident:
        return
    for owner_id in owners or ():
        try:
            await lead_desk.record_lead(pool, int(owner_id), ident, kind="join_request", bot_id=0,
                                        chat_id=int(chat.get("id") or 0), title=chat.get("title") or "")
        except Exception:
            log.debug("join_check.record_leads", exc_info=True)


async def start(pool, bot, settings: dict[str, Any] | None, cjr: dict[str, Any]) -> bool:
    """Написать подавшему заявку и поставить проверку. True — владельцу не писать."""
    if not enabled(settings):
        return False
    chat = cjr.get("chat") or {}
    chat_id = int(chat.get("id") or 0)
    user_id = int((cjr.get("from") or {}).get("id") or 0)
    dm = int(cjr.get("user_chat_id") or 0)
    if not chat_id or not user_id or not dm:
        return False
    timeout = timeout_for(settings)
    try:
        sent = await bot.send_message(dm, prompt_text(chat.get("title") or "", timeout),
                                      parse_mode="HTML", reply_markup=_markup(chat_id))
    except Exception as e:  # noqa: BLE001 — не дошло до человека: решит владелец
        log.info("join_check: не удалось написать заявителю chat=%s user=%s: %s",
                 chat_id, user_id, str(e)[:160])
        return False
    await cg.captcha_add(pool, chat_id, user_id, int(getattr(sent, "message_id", 0) or 0),
                         timeout, ACTION_JOIN)
    log.info("join_check: проверка отправлена chat=%s user=%s", chat_id, user_id)
    return True


async def passed(pool, bot, chat_id: int, user_id: int) -> str:
    """Человек нажал «Я не бот». Возвращает текст ответа на кнопку."""
    pending = await cg.captcha_get(pool, chat_id, user_id)
    if not pending or pending.get("action") != ACTION_JOIN:
        return "Проверка уже не действует. Подайте заявку снова."
    await cg.captcha_resolve(pool, chat_id, user_id)
    try:
        await bot.approve_chat_join_request(chat_id, user_id)
    except Exception as e:  # noqa: BLE001
        from services.bot_event_notify import join_error_ru

        msg = join_error_ru(str(e))
        log.info("join_check: не удалось одобрить chat=%s user=%s: %s", chat_id, user_id, str(e)[:160])
        return msg
    await cg.captcha_add(pool, chat_id, user_id, 0, PASSED_TTL, ACTION_PASSED)
    log.info("join_check: заявка одобрена после проверки chat=%s user=%s", chat_id, user_id)
    return "Спасибо! Заявка одобрена — добро пожаловать."


async def open_chat_markup(bot, chat_id: int):
    """Кнопка «Открыть чат» после одобрения: публичная ссылка или основная пригласительная."""
    try:
        chat = await bot.get_chat(chat_id)
        link = (f"https://t.me/{chat.username}" if getattr(chat, "username", None)
                else getattr(chat, "invite_link", None) or "")
    except Exception:
        log.debug("join_check.open_chat_markup", exc_info=True)
        link = ""
    if not link:
        return None
    from aiogram.utils.keyboard import InlineKeyboardBuilder

    kb = InlineKeyboardBuilder()
    kb.button(text="💬 Открыть чат", url=link)
    return kb.as_markup()


async def consume_passed(pool, chat_id: int, user_id: int) -> bool:
    """Новичок уже прошёл проверку заявки? Отметка снимается — капча в чате не нужна."""
    try:
        row = await cg.captcha_get(pool, chat_id, user_id)
        if row and row.get("action") == ACTION_PASSED:
            await cg.captcha_resolve(pool, chat_id, user_id)
            return True
    except Exception:
        log.debug("join_check.consume_passed", exc_info=True)
    return False


async def expire(bot, row: dict[str, Any]) -> None:
    """Дедлайн вышел. Не проверенную заявку отклоняем, «прошёл» просто забываем."""
    if row.get("action") != ACTION_JOIN:
        return
    chat_id, user_id = int(row["chat_id"]), int(row["user_id"])
    try:
        await bot.decline_chat_join_request(chat_id, user_id)
    except Exception:
        log.debug("join_check: отклонение просроченной заявки", exc_info=True)
    if row.get("captcha_msg_id"):
        try:
            await bot.edit_message_text(
                "⏳ Время на проверку вышло, заявка отклонена. Её можно подать снова.",
                chat_id=user_id, message_id=int(row["captcha_msg_id"]))
        except Exception:
            log.debug("join_check: правка сообщения проверки", exc_info=True)
    log.info("join_check: проверка не пройдена, заявка отклонена chat=%s user=%s", chat_id, user_id)
