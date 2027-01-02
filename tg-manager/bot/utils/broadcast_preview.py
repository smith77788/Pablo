"""Кнопки предпросмотра рассылки привязаны к показанному черновику.

Владелец видит предпросмотр и жмёт «Запустить», «Тест себе», «Добавить кнопку»
или «Отмена». Раньше кнопки читали последние данные FSM, поэтому кнопка старого
сообщения запускала уже другой текст, другого бота или чужой сегмент. Теперь у
каждого показанного черновика свой номер, и кнопка действует только на него.
"""
import time
from secrets import randbits

from bot.states import Broadcast

STALE = "Этот предпросмотр устарел. Откройте актуальный черновик."
ALREADY = "Эта рассылка уже запущена."

# Номера черновиков, по которым уже нажали «Запустить». aiogram разбирает
# нажатия параллельными задачами, а черновик из FSM снимается только после
# нескольких запросов к базе, поэтому двойное нажатие проходило проверку
# дважды и создавало две рассылки на всю аудиторию. Занять номер — одна
# синхронная операция без await между проверкой и записью, поэтому из двух
# одновременных нажатий проходит ровно одно. Номер случайный (48 бит), процесс
# один (одна реплика), запись живёт час.
_LAUNCHED: dict[int, float] = {}
_LAUNCH_TTL_S = 3600.0


def claim_launch(preview_id: int) -> bool:
    """True — этот черновик запускаем впервые; False — его уже запустили."""
    now = time.monotonic()
    for pid in [k for k, t in _LAUNCHED.items() if now - t > _LAUNCH_TTL_S]:
        _LAUNCHED.pop(pid, None)
    if preview_id in _LAUNCHED:
        return False
    _LAUNCHED[preview_id] = now
    return True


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


async def launch(callback, callback_data, state) -> dict | None:
    """Как current, но для «Запустить»: черновик запускается один раз.

    Номер занимается сразу после проверки, до любых запросов к базе, так что из
    двух одновременных нажатий проходит одно (см. claim_launch)."""
    data = await current(callback, callback_data, state)
    if data is None:
        return None
    if not claim_launch(callback_data.broadcast_id):
        await callback.answer(ALREADY, show_alert=True)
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
