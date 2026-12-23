"""Код Infragram перед опасным действием — и в боте тоже.

Зачем. Код Infragram (services/owner_guard) — вторая стена на случай, когда
чужой человек открыл Telegram владельца. Мини-апп спрашивал код перед удалением
аккаунта и всех данных, а бот делал то же самое без кода и без сигнала
владельцу: тот, кто открыл Telegram, удалял аккаунты из бота, минуя стену.

Здесь одна дверь для бота. Код у бота не спрашиваем: введённый в чат, он
остался бы в переписке, которую видит тот же человек. Если код поставлен,
бот отправляет в мини-апп, где код спросят. Сигнал владельцу после действия
уходит всем, с кодом и без, как в мини-аппе.
"""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)

REFUSAL = ("🔒 Это действие защищено кодом Infragram. Сделайте его в мини-аппе: "
           "там приложение спросит код.")


async def refused(pool, owner_id: int, event) -> bool:
    """True — код поставлен, действие в боте закрыто, человеку уже ответили."""
    from services import owner_guard

    st = await owner_guard.get_state(pool, int(owner_id))
    if not st.get("has_pin"):
        return False
    is_callback = hasattr(event, "message") and hasattr(event, "data")
    try:
        if is_callback:
            await event.answer(REFUSAL, show_alert=True)
        else:
            await event.answer(REFUSAL)
    except Exception:
        # Кнопка уже отвечена — тогда отдельным сообщением в тот же чат.
        try:
            await event.message.answer(REFUSAL)
        except Exception:
            log.debug("danger_gate: отказ не доставлен owner=%s", owner_id, exc_info=True)
    return True


def done(pool, owner_id: int, kind: str, detail: str | None = None) -> None:
    """Сигнал владельцу об уже сделанном опасном действии (в фоне, не бросает)."""
    try:
        from services import owner_guard
        from services.bg_tasks import spawn

        spawn(owner_guard.alert_drain(pool, int(owner_id), kind, detail), name="owner_drain")
    except Exception:
        log.debug("danger_gate: сигнал не поставлен owner=%s kind=%s", owner_id, kind,
                  exc_info=True)
