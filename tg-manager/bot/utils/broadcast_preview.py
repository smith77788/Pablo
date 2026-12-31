"""Кнопки предпросмотра рассылки привязаны к показанному черновику.

Владелец видит предпросмотр и жмёт «Запустить», «Тест себе», «Добавить кнопку»
или «Отмена». Раньше кнопки читали последние данные FSM, поэтому кнопка старого
сообщения запускала уже другой текст, другого бота или чужой сегмент. Теперь у
каждого показанного черновика свой номер, и кнопка действует только на него.
"""
from secrets import randbits

from bot.states import Broadcast

STALE = "Этот предпросмотр устарел. Откройте актуальный черновик."


def new_preview_id() -> int:
    # Не больше 15 цифр, чтобы callback_data уложилась в 64 байта Telegram.
    return randbits(48) + 1


def matches_preview(data: dict, bot_id: int, preview_id: int) -> bool:
    expected, expected_bot = data.get("preview_id"), data.get("bot_id")
    return (
        type(expected_bot) is int and expected_bot > 0 and expected_bot == bot_id
        and type(expected) is int and expected > 0 and expected == preview_id
    )


async def current(callback, callback_data, state) -> dict | None:
    """Данные черновика, если кнопка от показанного сейчас предпросмотра."""
    data = await state.get_data()
    if (await state.get_state() != Broadcast.confirming.state
            or not matches_preview(data, callback_data.bot_id, callback_data.broadcast_id)):
        await callback.answer(STALE, show_alert=True)
        return None
    return data


async def fresh(state, data: dict, step) -> None:
    """Новый черновик: прежние текст, сегмент, кнопки и номер не переносятся."""
    await state.set_state(None)
    await state.set_data(data)
    await state.set_state(step)


async def fresh_preview(state, **data) -> int:
    """Новый черновик сразу в предпросмотре; возвращает его номер."""
    preview_id = new_preview_id()
    await fresh(state, {**data, "preview_id": preview_id}, Broadcast.confirming)
    return preview_id


async def show(state, step, data: dict, **changes) -> int | None:
    """Записать показанный черновик, если пока шла проверка, его не подменили.

    None — черновик сменили в другом сообщении; старый предпросмотр не
    показываем и не смешиваем его текст с новым сегментом.
    """
    if await state.get_state() != step.state or await state.get_data() != data:
        return None
    preview_id = new_preview_id()
    await state.set_data({**data, **changes, "preview_id": preview_id})
    await state.set_state(Broadcast.confirming)
    return preview_id
