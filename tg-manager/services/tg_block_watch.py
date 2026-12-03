"""Запись блокировок Telegram и сводный алерт о волне — слой базы и уведомлений.

Решения (что считать блокировкой, когда волна) — в `services/tg_block.py`;
здесь только то, что ходит в базу и шлёт уведомления. Зовут это сверка
каналов (`drift_detector`) и сторож ботов (`auto_responder.notify_broken_bots`).

Всё fail-soft: сбой записи статуса не должен ронять сверку, которая в том же
круге обновляет карточки остальных каналов.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

import asyncpg

from services import tg_block

log = logging.getLogger(__name__)


async def mark_channel_blocked(pool: asyncpg.Pool, owner_id: int, channel_id: int,
                               reason: str) -> bool:
    """Отметить канал заблокированным. True — отметка НОВАЯ (раньше не стояла).

    Время первой отметки не переписывается: «заблокирован с» должно значить
    момент, когда блокировку увидели впервые, а не последнюю сверку.
    """
    try:
        newly = await pool.fetchval(
            "UPDATE managed_channels SET tg_blocked_at=now(), tg_block_reason=$3 "
            "WHERE owner_id=$1 AND channel_id=$2 AND tg_blocked_at IS NULL "
            "RETURNING 1",
            int(owner_id), int(channel_id), (reason or "")[:300])
        if not newly:
            await pool.execute(
                "UPDATE managed_channels SET tg_block_reason=$3 "
                "WHERE owner_id=$1 AND channel_id=$2 AND tg_blocked_at IS NOT NULL "
                "AND tg_block_reason IS DISTINCT FROM $3",
                int(owner_id), int(channel_id), (reason or "")[:300])
        return bool(newly)
    except Exception as e:
        log.warning("tg_block_watch: отметка блокировки канала %s не записана: %s",
                    channel_id, e)
        return False


async def clear_channel_blocked(pool: asyncpg.Pool, owner_id: int,
                                channel_id: int) -> bool:
    """Снять отметку. True — канал БЫЛ заблокирован и теперь снова доступен."""
    try:
        was = await pool.fetchval(
            "UPDATE managed_channels SET tg_blocked_at=NULL, tg_block_reason=NULL "
            "WHERE owner_id=$1 AND channel_id=$2 AND tg_blocked_at IS NOT NULL "
            "RETURNING 1",
            int(owner_id), int(channel_id))
        return bool(was)
    except Exception as e:
        log.warning("tg_block_watch: отметка блокировки канала %s не снята: %s",
                    channel_id, e)
        return False


_WAVE_COUNTS_SQL = """
SELECT
  (SELECT COUNT(DISTINCT channel_id) FROM managed_channels
    WHERE owner_id=$1 AND tg_blocked_at > now() - make_interval(mins => $2))
    AS blocked_channels,
  (SELECT COUNT(*) FROM removed_channels
    WHERE owner_id=$1 AND reason='gone'
      AND removed_at > now() - make_interval(mins => $2))
    AS lost_channels,
  (SELECT COUNT(*) FROM managed_bots
    WHERE added_by=$1 AND deleted_at IS NULL AND is_active=FALSE
      AND last_error='unauthorized' AND fail_streak >= $3
      AND last_error_at > now() - make_interval(mins => $2))
    AS dead_bots
"""

_WAVE_NAMES_SQL = """
SELECT name FROM (
  SELECT COALESCE(NULLIF(title,''), '@'||username, '#'||channel_id::text) AS name,
         tg_blocked_at AS at
    FROM managed_channels
   WHERE owner_id=$1 AND tg_blocked_at > now() - make_interval(mins => $2)
  UNION ALL
  SELECT COALESCE(NULLIF(title,''), '@'||username, '#'||channel_id::text), removed_at
    FROM removed_channels
   WHERE owner_id=$1 AND reason='gone'
     AND removed_at > now() - make_interval(mins => $2)
  UNION ALL
  SELECT COALESCE('@'||username, NULLIF(first_name,''), 'бот #'||bot_id::text),
         last_error_at
    FROM managed_bots
   WHERE added_by=$1 AND deleted_at IS NULL AND is_active=FALSE
     AND last_error='unauthorized' AND fail_streak >= $3
     AND last_error_at > now() - make_interval(mins => $2)
) t ORDER BY at DESC LIMIT 8
"""


async def check_wave(pool: asyncpg.Pool, bot, owner_id: int) -> dict | None:
    """Если у владельца за окно упало много ресурсов — одно сводное уведомление.

    Возвращает записанную волну ({total, …}) или None, если сообщать не о чем.
    """
    from services.bot_health import FAIL_STREAK_TO_ALERT

    window = tg_block.WAVE_WINDOW_MINUTES
    try:
        row = await pool.fetchrow(_WAVE_COUNTS_SQL, int(owner_id), window,
                                  FAIL_STREAK_TO_ALERT)
    except Exception as e:
        log.debug("tg_block_watch: подсчёт волны владельца %s не удался: %s", owner_id, e)
        return None
    if not row:
        return None
    blocked = int(row["blocked_channels"] or 0)
    lost = int(row["lost_channels"] or 0)
    dead = int(row["dead_bots"] or 0)
    total = blocked + lost + dead
    if total < tg_block.WAVE_MIN_RESOURCES:
        return None

    last = None
    try:
        last = await pool.fetchrow(
            "SELECT total, detected_at FROM tg_block_waves WHERE owner_id=$1 "
            "ORDER BY detected_at DESC LIMIT 1", int(owner_id))
    except Exception as e:
        # Не знаем, сообщали ли уже, — молчим: повтор волны хуже паузы на круг.
        log.debug("tg_block_watch: прошлая волна владельца %s не прочитана: %s", owner_id, e)
        return None
    last_total = last_age = None
    if last:
        last_total = int(last["total"] or 0)
        at = last["detected_at"]
        if isinstance(at, datetime):
            if at.tzinfo is None:
                at = at.replace(tzinfo=timezone.utc)
            last_age = (datetime.now(timezone.utc) - at).total_seconds() / 3600
    if not tg_block.decide_wave(total, last_total=last_total, last_age_hours=last_age):
        return None

    names: list[str] = []
    try:
        names = [r["name"] for r in await pool.fetch(
            _WAVE_NAMES_SQL, int(owner_id), window, FAIL_STREAK_TO_ALERT) or []]
    except Exception as e:
        log.debug("tg_block_watch: имена волны не прочитаны: %s", e)

    # Сначала запись, потом уведомление: запись — это и есть «уже сообщили».
    # Потерянное уведомление дешевле повторного шквала.
    try:
        await pool.execute(
            "INSERT INTO tg_block_waves (owner_id, blocked_channels, lost_channels, "
            "dead_bots, total, names) VALUES ($1,$2,$3,$4,$5,$6::jsonb)",
            int(owner_id), blocked, lost, dead, total,
            json.dumps(names, ensure_ascii=False))
    except Exception as e:
        log.warning("tg_block_watch: волна владельца %s не записана: %s", owner_id, e)
        return None
    log.warning("tg_block_watch: владелец %s — упало %d ресурсов разом "
                "(заблокировано %d, недоступно %d, ботов %d)",
                owner_id, total, blocked, lost, dead)
    try:
        from database import db
        await db.notify_if_enabled(
            pool, bot, int(owner_id), "restriction",
            tg_block.build_wave_alert(blocked_channels=blocked, lost_channels=lost,
                                      dead_bots=dead, names=names),
            dedup_key=f"tg_block_wave:{owner_id}:{total}")
    except Exception:
        log.debug("tg_block_watch: уведомление о волне владельца %s не ушло", owner_id)
    return {"total": total, "blocked_channels": blocked,
            "lost_channels": lost, "dead_bots": dead, "names": names}


async def block_summary(pool: asyncpg.Pool, owner_id: int) -> dict:
    """Для экрана «Каналы и боты»: сколько заблокировано сейчас и последняя волна.

    Волну показываем, пока она свежая (сутки): старая сводка — шум.
    """
    out: dict = {"blocked": 0, "wave": None}
    try:
        out["blocked"] = int(await pool.fetchval(
            "SELECT COUNT(DISTINCT channel_id) FROM managed_channels "
            "WHERE owner_id=$1 AND tg_blocked_at IS NOT NULL", int(owner_id)) or 0)
        w = await pool.fetchrow(
            "SELECT detected_at, blocked_channels, lost_channels, dead_bots, total "
            "FROM tg_block_waves WHERE owner_id=$1 "
            "AND detected_at > now() - interval '24 hours' "
            "ORDER BY detected_at DESC LIMIT 1", int(owner_id))
        if w:
            at = w["detected_at"]
            out["wave"] = {
                "detected_at": at.isoformat() if hasattr(at, "isoformat") else str(at),
                "blocked_channels": int(w["blocked_channels"] or 0),
                "lost_channels": int(w["lost_channels"] or 0),
                "dead_bots": int(w["dead_bots"] or 0),
                "total": int(w["total"] or 0),
            }
    except Exception as e:
        log.debug("tg_block_watch: сводка блокировок владельца %s не прочитана: %s",
                  owner_id, e)
    return out
