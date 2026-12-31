"""Bind a chat's broadcast buttons to the displayed draft, not latest FSM data.

Кнопки «Запустить», «Тест», «Кнопка» и «Отмена» несут номер показанного
предпросмотра. Нажатие старой кнопки после того, как черновик заменили
(другой сегмент, другой текст, другой бот), ничего не запускает: иначе
рассылка ушла бы с данными, которых владелец на экране не видел.
"""
import html
from secrets import randbits

from bot.states import Broadcast

STALE_PREVIEW = "Этот предпросмотр устарел. Откройте актуальный черновик."


def new_preview_id() -> int:
    # At most 15 decimal digits so the Telegram callback fits its byte limit.
    return randbits(48) + 1


def matches_preview(data: dict, bot_id: int, preview_id: int) -> bool:
    expected = data.get("preview_id")
    expected_bot = data.get("bot_id")
    return (
        type(expected_bot) is int and expected_bot > 0 and expected_bot == bot_id
        and type(expected) is int and expected > 0 and expected == preview_id
    )


async def current_preview(callback, callback_data, state) -> dict | None:
    """The draft behind this exact preview, or None after an alert."""
    data = await state.get_data()
    if (await state.get_state() != Broadcast.confirming.state
            or not matches_preview(data, callback_data.bot_id, callback_data.broadcast_id)):
        await callback.answer(STALE_PREVIEW, show_alert=True)
        return None
    return data


async def start_draft(state, new_state, data: dict) -> None:
    """Replace the whole draft: nothing from an earlier one carries over."""
    await state.set_state(None)
    await state.set_data(data)
    await state.set_state(new_state)


async def show_preview(state, base: dict, updates: dict, expected_state=None) -> int | None:
    """Store the shown draft with a fresh preview id and move to confirming.

    `base` is the draft read when the handler started. With expected_state, a
    delayed result (a slow count or check) does not merge old content or a
    new id into a draft that was replaced meanwhile: nothing changes and None
    is returned.
    """
    if expected_state is not None and (
        await state.get_state() != expected_state.state or await state.get_data() != base
    ):
        return None
    preview_id = new_preview_id()
    await state.set_data({**base, **updates, "preview_id": preview_id})
    await state.set_state(Broadcast.confirming)
    return preview_id


async def fresh_preview(state, data: dict) -> int:
    """A preview for a brand-new draft (template), with nothing carried over."""
    await state.set_state(None)
    return await show_preview(state, data, {})


def preview_caption(data: dict, count: int, buttons: list | None = None) -> str:
    """The confirmation text for the draft as it will be sent."""
    header = ("📸 <b>Фото + подпись:</b>\n\n" if data.get("photo_file_id")
              else "📢 <b>Предпросмотр:</b>\n\n")
    # Escape user text: HTML special chars would break parse_mode="HTML".
    # The broadcast sends the raw text; only the preview wrapper uses tags.
    out = f"{header}{html.escape(data.get('text') or '')}\n\n"
    if buttons:
        btn_list = "\n".join(f"  • {b['text']} → {b['url']}" for b in buttons)
        out += f"🔘 <b>Кнопки:</b>\n{btn_list}\n\n"
    if data.get("segment_lang"):
        out += f"🎯 Сегмент: <b>{data['segment_lang'].upper()}</b>\n"
    return out + f"Получателей: <b>{count}</b> чел.\nЗапустить?"
