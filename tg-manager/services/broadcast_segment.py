"""Получатели рассылки ботом из черновика FSM — без молчаливого «всем».

Если владелец выбирал сегмент (язык, новые за 7/30 дней, метку), в черновике
есть segment_lang или segment_user_ids. Пустой, испорченный или пропавший
список — не «вся аудитория»: рассылка, которую владелец видел как сегмент,
не должна расшириться до всех подписчиков бота.
"""
from __future__ import annotations

import json

LOST = ("Сегмент получателей потерян. Выберите получателей заново — "
        "без них рассылка ушла бы всем подписчикам.")
_BIGINT_MAX = (1 << 63) - 1

# Рассылку операции run_broadcast старт процесса не поднимает мимо очереди:
# расписание, пауза, одобрение и ещё не начатая отправка решаются операцией
# (database/db.get_interrupted_broadcasts, алиасы b — broadcasts).
HELD_BY_QUEUE = (
    "EXISTS (SELECT 1 FROM operation_queue oq WHERE oq.op_type = 'run_broadcast' "
    "AND oq.owner_id = b.created_by AND oq.params->>'broadcast_id' = b.id::text "
    "AND (oq.scheduled_for > NOW() OR oq.pause_requested IS TRUE "
    "OR oq.requires_approval IS TRUE OR oq.status NOT IN ('running', 'pending') "
    "OR b.status = 'pending'))")


def targets(data: dict) -> tuple[bool, list[int] | None]:
    """(годится ли, список id или None = вся аудитория)."""
    if "segment_lang" not in data and "segment_user_ids" not in data:
        return True, None
    ids = data.get("segment_user_ids")
    if (not isinstance(ids, list) or not ids
            or not all(type(i) is int and 0 < i <= _BIGINT_MAX for i in ids)):
        return False, None
    return True, ids


def receipt(kind: str | None, raw) -> tuple[bool, list[int] | None]:
    """Получатели прерванной рассылки по её записи в БД (рестарт процесса).

    NULL — вся аудитория, JSON-массив id — ровно эти люди (и пустой — никто).
    Остальное (null, объект, строка, число, не-id в массиве) — испорченная
    запись: её не поднимаем, а не шлём всем подписчикам.
    """
    if kind is None:
        return True, None
    if kind != "array":
        return False, None
    try:
        ids = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return False, None
    if isinstance(ids, list) and all(type(i) is int and 0 < i <= _BIGINT_MAX for i in ids):
        return True, ids
    return False, None
