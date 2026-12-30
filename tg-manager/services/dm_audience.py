"""Кого рассылка тронет на самом деле: предпросмотр аудитории перед запуском.

ЧТО БЫЛО. Кнопка «Запустить» уходила в движок вслепую. Сколько человек
получит сообщение СЕЙЧАС — никто не знал: аудиторию считает движок уже
внутри операции, и первое честное число владелец видел в отчёте, когда
аккаунты уже писали. Отказы из реестра «не писать» и уже обработанных в
прошлых прогонах отсекает тот же движок — до запуска их не видел никто.
INTENT, пункт 2, требует предпросмотра у любого массового действия.

КАК ТЕПЕРЬ. Тем же чтением, что и движок (``dm_engine._get_targets`` —
запрос без записи, и тот же список типов аудитории), считаем до запуска:
кому уйдёт, сколько отсечёт реестр отказов, сколько уже обработано в прошлых
прогонах, и сколько это примерно займёт по текущему темпу.

ЧЕСТНОСТЬ. Реестр отказов читается строго (``strict=True``): непрочитанный
реестр нельзя считать пустым — именно по этому признаку движок отказывается
рассылать вовсе. Если предпросмотр не сложился, экран скажет «не посчитали», а
не нарисует ноль: ноль на этом месте — это обещание, что рассылка никого не
тронет.
"""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)


async def preview(pool, owner_id: int, campaign_id: int) -> dict | None:
    """Что сделает запуск этой кампании. None — посчитать не удалось."""
    try:
        row = await pool.fetchrow(
            "SELECT id, owner_id, name, target_type, target_id, status, params "
            "FROM dm_campaigns WHERE id=$1 AND owner_id=$2",
            int(campaign_id), int(owner_id))
    except Exception:
        log.exception("dm_audience.preview fetch owner=%s campaign=%s",
                      owner_id, campaign_id)
        return None
    if not row:
        return None
    campaign = dict(row)
    from services import dm_engine as _de

    try:
        targets = await _de._get_targets(pool, campaign)
    except Exception:
        log.exception("dm_audience.preview targets campaign=%s", campaign_id)
        return None

    opted_out = 0
    try:
        from services import contact_opt_out as _coo
        opted = await _coo.load_opted_out(pool, int(owner_id), strict=True)
        if opted:
            targets, opted_out = _de.filter_opted_out(targets, opted)
    except Exception:
        # Реестр не прочитан — движок в этом случае рассылать откажется, и
        # предпросмотр обязан сказать то же самое, а не «отказов нет».
        log.warning("dm_audience: реестр «не писать» не прочитан", exc_info=True)
        return None

    done = 0
    try:
        done = int(await pool.fetchval(
            "SELECT COUNT(*) FROM dm_campaign_log WHERE campaign_id=$1 "
            "AND status IN ('sent','blocked','skip','unconfirmed')",
            int(campaign_id)) or 0)
    except Exception:
        log.warning("dm_audience: прошлые прогоны не посчитаны", exc_info=True)

    # Кто из оставшихся уже просил больше не писать (services/refusal_words).
    # Реестр их не отсёк: туда вносит тап оператора, а просьба осталась словами
    # в переписке. Запрета здесь нет — решать владельцу, — но сказать обязаны
    # ДО запуска, а не в отчёте.
    asked_stop = None
    try:
        from services import refusal_words as _rw
        asked_stop = await _rw.among_peers(
            pool, int(owner_id), [t.get("user_id") for t in targets])
    except Exception:
        log.warning("dm_audience: просьбы не писать не проверены", exc_info=True)
    params = campaign.get("params") if isinstance(campaign.get("params"), dict) else {}
    pace = (params or {}).get("pace")
    n = len(targets)
    return {
        "targets": n,
        "opted_out": int(opted_out),
        "already": done,
        "eta_seconds": _de.estimate_duration_seconds(
            campaign.get("target_type") or "", pace, n),
        # Ключ есть всегда: пустая строка — «проверили, таких нет», и это
        # другое сообщение, чем «проверить не вышло».
        "asked_stop": len((asked_stop or {}).get("ids") or ()),
        "asked_stop_note": _rw_warning(asked_stop),
    }


def _rw_warning(found):
    try:
        from services import refusal_words as _rw
        return _rw.warning(found)
    except Exception:
        log.warning("dm_audience: текст предупреждения не собран", exc_info=True)
        return ""
