"""Operation helper utilities for Telegram bot handlers.

Provides retry logic, progress display, and safe message editing
for bulk operations and callback query handling.
"""

from __future__ import annotations

import random
import re
from typing import TYPE_CHECKING

import asyncpg
from services.owner_time import when, when_y  # noqa: F401 — время в поясе владельца для обработчиков бота

if TYPE_CHECKING:
    # Только аннотации: import aiogram здесь тянет весь пакет на каждый
    # `import op_worker` (а с ним — все тесты воркера).
    from aiogram.types import CallbackQuery, Message

_FLOOD_RE = re.compile(r"flood.wait|FLOOD_WAIT|FloodWait", re.IGNORECASE)


def backoff(
    attempt: int, base: float = 2.0, cap: float = 120.0, *, jitter: bool = True
) -> float:
    """Calculate exponential backoff delay with optional jitter.

    Args:
        attempt: Current retry attempt number (0-based).
        base: Base multiplier for exponential growth.
        cap: Maximum delay in seconds.
        jitter: If True, adds +/-20% random variation.

    Returns:
        Delay in seconds.

    Example:
        >>> backoff(0)  # first retry: ~2s
        2.0
        >>> backoff(3)  # fourth retry: ~16s
        16.0
    """
    raw = min(base**attempt, cap)
    return raw * random.uniform(0.8, 1.2) if jitter else raw


def extract_flood_wait(exc: Exception, err_str: str) -> int:
    """Extract wait seconds from FloodWaitError or an error string.

    Returns 0 when the exception is not a flood wait.
    Supports Telethon FloodWaitError (.seconds) and string formats.

    Args:
        exc: The exception object (may have .seconds attribute).
        err_str: String representation of the error.

    Returns:
        Number of seconds to wait, or 0 if not a flood wait.
    """
    if hasattr(exc, "seconds"):
        try:
            return int(exc.seconds)
        except (TypeError, ValueError):
            pass
    if not _FLOOD_RE.search(err_str) and "A wait of" not in err_str:
        return 0
    m = re.search(r"(\d+)", err_str)
    if m:
        try:
            return int(m.group(1))
        except (ValueError, IndexError):
            pass
    return 60  # fallback when flood wait is detected but seconds are missing


def _acc_label(acc: asyncpg.Record) -> str:
    name = (acc["first_name"] or "").strip()
    uname = f"@{acc['username']}" if acc.get("username") else acc.get("phone", "")
    return f"{name} ({uname})" if name else uname


async def _get_active_accounts(
    pool: asyncpg.Pool,
    owner_id: int,
    *,
    pool_name: str | None = None,
    tags: list[str] | None = None,
    action_type: str = "default",
    respect_cooldown: bool = True,
) -> list[asyncpg.Record]:
    """Return active accounts through the central resource selector."""
    from services import resource_selector

    return await resource_selector.select_all_active(
        pool,
        owner_id,
        pool_name=pool_name,
        tags=tags,
        action_type=action_type,
        respect_cooldown=respect_cooldown,
    )


def _progress_bar(done: int, total: int, width: int = 10) -> str:
    filled = round(width * done / total) if total else 0
    return "#" * filled + "-" * (width - filled)


def _progress_text(title: str, done: int, total: int, ok: int, err: int) -> str:
    pct = round(100 * done / total) if total else 0
    bar = _progress_bar(done, total)
    return (
        f"⏳ <b>{title}</b> {done}/{total}\n"
        f"[{bar}] {pct}%\n"
        f"✅ Успешно: {ok} | ❌ Ошибок: {err}"
    )


def _format_duration(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    return f"{m} мин {s:02d}с" if m else f"{s}с"


async def safe_edit(
    callback: "CallbackQuery",
    text: str,
    reply_markup=None,
    parse_mode: str = "HTML",
) -> None:
    """Edit message. Dismisses the button spinner immediately, then updates content."""
    # Dismiss spinner right away — user gets instant feedback
    try:
        await callback.answer()
    except Exception:
        pass

    msg = callback.message
    # Duck-type вместо isinstance(..., Message): InaccessibleMessage и
    # не-сообщение отсекаются тем же способом, без runtime-импорта aiogram.
    if msg is None or not hasattr(msg, "edit_text"):
        return
    try:
        await msg.edit_text(text, parse_mode=parse_mode, reply_markup=reply_markup)
    except Exception as e:
        err = str(e).lower()
        if "message is not modified" in err:
            return
        if "there is no text in the message to edit" in err:
            try:
                await msg.edit_caption(caption=text, parse_mode=parse_mode, reply_markup=reply_markup)
            except Exception:
                pass
        elif "message to edit not found" in err or "message can't be edited" in err:
            try:
                await callback.bot.send_message(
                    callback.from_user.id, text, parse_mode=parse_mode, reply_markup=reply_markup
                )
            except Exception:
                pass


async def safe_answer(callback: "CallbackQuery", text: str = "", show_alert: bool = False) -> None:
    """Answer callback query, silently swallowing all Telegram errors.

    Covers: expired callbacks (~30s), already-answered, deleted messages.
    """
    try:
        await callback.answer(text=text, show_alert=show_alert)
    except Exception:
        pass


# ── Выход с терминального экрана ─────────────────────────────────────────────


def no_accounts_kb(*, back: object | None = None):
    """Клавиатура экрана «нет активных аккаунтов».

    Экран объясняет, что без аккаунта дальше нельзя, и раньше предлагал только
    «Назад»: человеку приходилось самому искать, где аккаунт добавляется. Здесь
    первая кнопка ведёт прямо к добавлению.
    """
    from aiogram.utils.keyboard import InlineKeyboardBuilder
    from bot.callbacks import AccCb, BmCb

    kb = InlineKeyboardBuilder()
    kb.button(text="➕ Добавить аккаунт", callback_data=AccCb(action="add"))
    if back is not None:
        kb.button(text="◀️ Назад", callback_data=back)
    kb.button(text="🏠 Главное меню", callback_data=BmCb(action="main"))
    kb.adjust(1, 2)
    return kb.as_markup()


def no_bots_kb(*, back: object | None = None):
    """Клавиатура экрана «у вас нет ботов»: первая кнопка — добавить бота,
    а не «Назад» и поиск раздела по подсказке в тексте."""
    from aiogram.utils.keyboard import InlineKeyboardBuilder
    from bot.callbacks import BmCb, BotCb

    kb = InlineKeyboardBuilder()
    kb.button(text="➕ Добавить бота", callback_data=BotCb(action="add"))
    if back is not None:
        kb.button(text="◀️ Назад", callback_data=back)
    kb.button(text="🏠 Главное меню", callback_data=BmCb(action="main"))
    kb.adjust(1, 2)
    return kb.as_markup()


async def show_no_accounts(callback, *, back: object | None = None) -> None:
    """Экран «нет аккаунтов» вместо всплывашки.

    Всплывашка «Нет аккаунтов.» закрывается, и человек остаётся на том же
    экране, не зная, где аккаунт добавляется. Здесь тот же ответ — экраном с
    кнопкой «➕ Добавить аккаунт» первой.
    """
    await safe_edit(
        callback,
        "📱 <b>Нет активных аккаунтов</b>\n\n"
        "Для этого действия нужен хотя бы один подключённый Telegram-аккаунт. "
        "Добавьте его — это займёт пару минут.",
        reply_markup=no_accounts_kb(back=back),
    )


async def show_no_bots(callback, *, back: object | None = None) -> None:
    """Экран «нет ботов» вместо всплывашки — с кнопкой «➕ Добавить бота»."""
    await safe_edit(
        callback,
        "🤖 <b>Нет подключённых ботов</b>\n\n"
        "Для этого действия нужен хотя бы один бот. Подключите его по токену "
        "от @BotFather.",
        reply_markup=no_bots_kb(back=back),
    )


async def ask_to_confirm(callback, *, question: str, yes, no,
                         yes_text: str = "🗑 Да, удалить") -> None:
    """Шаг «вы уверены?» перед необратимым действием.

    Кнопка «🗑 Удалить» у кампании, плана прогрева, ДНК-шаблона, вотчера и
    очереди операций удаляла с первого нажатия: промах пальцем по соседней
    «▶️ Запустить» стоил записи целиком. `yes` — исходный callback действия
    (обычно `callback_data.model_copy(update={"action": ...})`), `no` — куда
    вернуться.
    """
    from aiogram.utils.keyboard import InlineKeyboardBuilder

    await safe_answer(callback)
    kb = InlineKeyboardBuilder()
    kb.button(text=yes_text, callback_data=yes)
    kb.button(text="◀️ Отмена", callback_data=no)
    kb.adjust(1)
    await callback.message.edit_text(
        f"{question}\n\nОтменить это будет нельзя.",
        parse_mode="HTML",
        reply_markup=kb.as_markup(),
    )


def terminal_kb(*, back: object | None = None, back_text: str = "◀️ Назад"):
    """Клавиатура для финального экрана — «готово», «ошибка», «отменено».

    Такие экраны показываются и уходят: 96 из них в 37 хендлерах не имели ни
    одной кнопки, и пользователь мог только вспомнить команду `/menu`. Для
    экрана-ошибки это особенно плохо — человек уже столкнулся с проблемой и
    вместо выхода получает текст без действий.

    `back` — callback конкретного раздела, если он известен: возврат «туда,
    откуда пришёл» полезнее прыжка в корень. Не передан — ведём в главное
    меню, которое доступно всегда и не зависит от тарифа.
    """
    from aiogram.utils.keyboard import InlineKeyboardBuilder
    from bot.callbacks import BmCb

    kb = InlineKeyboardBuilder()
    if back is not None:
        kb.button(text=back_text, callback_data=back)
        kb.button(text="🏠 Главное меню", callback_data=BmCb(action="main"))
        kb.adjust(2)
    else:
        kb.button(text="🏠 Главное меню", callback_data=BmCb(action="main"))
        kb.adjust(1)
    return kb.as_markup()


def retry_kb(retry_cb: object, *, retry_text: str = "🔄 Попробовать снова", back: object | None = None):
    """Клавиатура для экрана ошибки, которую имеет смысл повторить.

    Отличается от `terminal_kb` наличием самого действия: если операция
    провалилась из-за сети или занятого имени, предложить повтор дешевле,
    чем заставлять пользователя проходить весь сценарий заново.
    """
    from aiogram.utils.keyboard import InlineKeyboardBuilder
    from bot.callbacks import BmCb

    kb = InlineKeyboardBuilder()
    kb.button(text=retry_text, callback_data=retry_cb)
    if back is not None:
        kb.button(text="◀️ Назад", callback_data=back)
    kb.button(text="🏠 Главное меню", callback_data=BmCb(action="main"))
    kb.adjust(1)
    return kb.as_markup()


def queued_op_kb(op_id: int, *, back: object | None = None):
    """Клавиатура экрана «операция поставлена в очередь».

    Раньше такие экраны заканчивались строкой «Прогресс: /ops» без единой
    кнопки: чтобы увидеть свою операцию, надо было помнить команду и потом
    искать её в списке. Первая кнопка открывает именно эту операцию.
    """
    from aiogram.utils.keyboard import InlineKeyboardBuilder
    from bot.callbacks import BmCb

    kb = InlineKeyboardBuilder()
    kb.button(text="📋 Детали операции", callback_data=BmCb(action="op_detail", op_id=op_id))
    if back is not None:
        kb.button(text="◀️ Назад", callback_data=back)
    kb.button(text="🏠 Главное меню", callback_data=BmCb(action="main"))
    kb.adjust(1, 2)
    return kb.as_markup()


def cancel_kb(*, back: object | None = None):
    """Клавиатура под запросом ввода («Введите…», «Пришлите…»).

    Без неё человек, передумавший на шаге мастера, оставался в состоянии
    ввода: любое следующее сообщение уходило в брошенный шаг, а выйти можно
    было только командой /cancel, которую надо знать. «Отменить» ведёт в
    главное меню, а оно само завершает мастер (`state.clear()`).
    """
    from aiogram.utils.keyboard import InlineKeyboardBuilder
    from bot.callbacks import BmCb

    kb = InlineKeyboardBuilder()
    if back is not None:
        kb.button(text="◀️ Назад", callback_data=back)
    kb.button(text="✖️ Отменить", callback_data=BmCb(action="main"))
    kb.adjust(2 if back is not None else 1)
    return kb.as_markup()
