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
from datetime import datetime, timedelta, timezone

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
    WHERE added_by=$1 AND deleted_at IS NULL
      AND ((is_active=FALSE AND last_error='unauthorized' AND fail_streak >= $3
            AND last_error_at > now() - make_interval(mins => $2))
           OR tg_blocked_at > now() - make_interval(mins => $2)))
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
         GREATEST(last_error_at, tg_blocked_at)
    FROM managed_bots
   WHERE added_by=$1 AND deleted_at IS NULL
     AND ((is_active=FALSE AND last_error='unauthorized' AND fail_streak >= $3
           AND last_error_at > now() - make_interval(mins => $2))
          OR tg_blocked_at > now() - make_interval(mins => $2))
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


async def block_summary(pool: asyncpg.Pool, owner_id: int, *, strict: bool = False) -> dict | None:
    """Для экрана «Каналы и боты»: сколько заблокировано сейчас и последняя волна.

    Волну показываем, пока она свежая (сутки): старая сводка — шум.
    """
    out: dict = {"blocked": 0, "wave": None}
    try:
        blocked = await pool.fetchval(
            "SELECT COUNT(DISTINCT channel_id) FROM managed_channels "
            "WHERE owner_id=$1 AND tg_blocked_at IS NOT NULL", int(owner_id))
        if strict and (type(blocked) is not int or blocked < 0):
            raise ValueError("invalid block count")
        out["blocked"] = int(blocked or 0)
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
        if strict:
            log.warning("channel block summary unavailable")
            return None
        log.debug("tg_block_watch: сводка блокировок владельца %s не прочитана: %s",
                  owner_id, e)
    return out


# ── Замена заблокированного канала (по кнопке владельца) ─────────────────────
#
# Владелец выбрал «замена с подтверждением» (03.12.2026): система сама ничего
# не создаёт. Кнопка «Заменить канал» ставит обычную операцию создания канала
# (bulk_create_channels, со всеми её защитами: возраст и доверие аккаунта,
# пейсинг, журнал от повторного создания) с пометкой replaces_channel_id, а
# исполнитель после создания зовёт adopt_replacement — передать новому каналу
# ведение старого.

_REPLACE_OP = "bulk_create_channels"


async def pending_replacement_op(pool: asyncpg.Pool, owner_id: int,
                                 channel_id: int) -> int | None:
    """Уже стоящая в очереди замена этого канала — чтобы второй тап не создал второй."""
    try:
        return await pool.fetchval(
            "SELECT id FROM operation_queue WHERE owner_id=$1 AND op_type=$2 "
            "AND status IN ('pending','running','paused') "
            "AND params->>'replaces_channel_id' = $3 ORDER BY id DESC LIMIT 1",
            int(owner_id), _REPLACE_OP, str(int(channel_id)))
    except Exception as e:
        # Не знаем — значит не пускаем: второй созданный канал не откатить.
        log.warning("tg_block_watch: очередь замен не прочитана: %s", e)
        raise


async def adopt_replacement(pool: asyncpg.Pool, owner_id: int, old_channel_id: int,
                            new_channel_id: int) -> bool:
    """Передать новому каналу ведение старого (заблокированного).

    * у старого ставится tg_replaced_by — экран показывает, чем он заменён,
      и кнопка замены больше не предлагается;
    * настройки виртуального администратора (тема, тон, бриф, расписание)
      копируются на новый канал, у старого выключаются: если Telegram
      блокировку снимет, два канала не будут вести одно и то же;
    * описание старого канала переносится в карточку нового.
    Всё одной транзакцией: половинчатая передача хуже никакой.
    """
    owner_id, old_id, new_id = int(owner_id), int(old_channel_id), int(new_channel_id)
    try:
        async with pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    "UPDATE managed_channels SET tg_replaced_by=$3 "
                    "WHERE owner_id=$1 AND channel_id=$2", owner_id, old_id, new_id)
                await conn.execute(
                    "UPDATE managed_channels n SET about=o.about "
                    "FROM managed_channels o WHERE n.owner_id=$1 AND n.channel_id=$3 "
                    "AND o.owner_id=$1 AND o.channel_id=$2 "
                    "AND COALESCE(n.about,'')='' AND COALESCE(o.about,'')<>''",
                    owner_id, old_id, new_id)
                row = await conn.fetchrow(
                    "SELECT * FROM va_channel_admin WHERE owner_id=$1 AND channel_id=$2",
                    owner_id, old_id)
                if row:
                    data = dict(row)
                    data.pop("id", None)
                    data["channel_id"] = new_id
                    # Свежий канал: прошлые ошибки и ссылки на чужие операции
                    # к нему не относятся, расписание начинается заново.
                    for k in ("last_error", "last_op_id", "last_post_at"):
                        if k in data:
                            data[k] = None
                    if "next_post_at" in data:
                        # Первый пост — не сразу: только что созданный канал,
                        # немедленно начавший постить, выглядит как фабрика.
                        data["next_post_at"] = (datetime.now(timezone.utc)
                                                + timedelta(hours=2))
                    cols = list(data)
                    marks = ", ".join(f"${i}" for i in range(1, len(cols) + 1))
                    # Имена колонок — из самой таблицы (SELECT *), не из запроса.
                    await conn.execute(
                        f"INSERT INTO va_channel_admin ({', '.join(cols)}) "
                        f"VALUES ({marks}) ON CONFLICT (owner_id, channel_id) DO NOTHING",
                        *[data[c] for c in cols])
                    await conn.execute(
                        "UPDATE va_channel_admin SET enabled=FALSE "
                        "WHERE owner_id=$1 AND channel_id=$2", owner_id, old_id)
        return True
    except Exception as e:
        log.warning("tg_block_watch: передача ведения %s → %s не удалась: %s",
                    old_id, new_id, e)
        return False


# ── Ограничение на отдельных платформах, скрытие из поиска, боты (v429) ──────

async def sync_partial(pool: asyncpg.Pool, owner_id: int, partial: dict,
                       clean_ids: list) -> None:
    """Записать «ограничен только на платформах» по итогу пачки сверки.

    partial — {channel_id: причина} у ограниченных частично; clean_ids — каналы,
    ответившие без ограничения: у них отметка снимается. Два запроса на пачку,
    и пишутся только изменившиеся строки.
    """
    try:
        if partial:
            ids = [int(k) for k in partial]
            await pool.execute(
                "UPDATE managed_channels mc SET tg_partial_reason=v.reason "
                "FROM unnest($2::bigint[], $3::text[]) AS v(channel_id, reason) "
                "WHERE mc.owner_id=$1 AND mc.channel_id=v.channel_id "
                "AND mc.tg_partial_reason IS DISTINCT FROM v.reason",
                int(owner_id), ids, [str(partial[k])[:300] for k in partial])
        if clean_ids:
            await pool.execute(
                "UPDATE managed_channels SET tg_partial_reason=NULL "
                "WHERE owner_id=$1 AND channel_id = ANY($2::bigint[]) "
                "AND tg_partial_reason IS NOT NULL",
                int(owner_id), [int(c) for c in clean_ids])
    except Exception as e:
        log.warning("tg_block_watch: частичные ограничения владельца %s не записаны: %s",
                    owner_id, e)


async def set_search_hidden(pool: asyncpg.Pool, owner_id: int, channel_id: int,
                            hidden: bool) -> bool:
    """Отметить/снять «скрыт из поиска» (теневой бан публичного канала).

    True — состояние ИЗМЕНИЛОСЬ (впервые скрыт или снова виден).
    """
    try:
        if hidden:
            q = ("UPDATE managed_channels SET tg_search_hidden_at=now() "
                 "WHERE owner_id=$1 AND channel_id=$2 AND tg_search_hidden_at IS NULL "
                 "RETURNING 1")
        else:
            q = ("UPDATE managed_channels SET tg_search_hidden_at=NULL "
                 "WHERE owner_id=$1 AND channel_id=$2 AND tg_search_hidden_at IS NOT NULL "
                 "RETURNING 1")
        return bool(await pool.fetchval(q, int(owner_id), int(channel_id)))
    except Exception as e:
        log.warning("tg_block_watch: отметка поиска канала %s не записана: %s", channel_id, e)
        return False


async def mark_bot_blocked(pool: asyncpg.Pool, owner_id: int, bot_id: int,
                           reason: str) -> bool:
    """Бот заблокирован Telegram. True — отметка НОВАЯ."""
    try:
        newly = await pool.fetchval(
            "UPDATE managed_bots SET tg_blocked_at=now(), tg_block_reason=$3 "
            "WHERE added_by=$1 AND bot_id=$2 AND tg_blocked_at IS NULL RETURNING 1",
            int(owner_id), int(bot_id), (reason or "")[:300])
        return bool(newly)
    except Exception as e:
        log.warning("tg_block_watch: отметка блокировки бота %s не записана: %s", bot_id, e)
        return False


async def clear_bot_blocked(pool: asyncpg.Pool, owner_id: int, bot_id: int) -> bool:
    try:
        return bool(await pool.fetchval(
            "UPDATE managed_bots SET tg_blocked_at=NULL, tg_block_reason=NULL "
            "WHERE added_by=$1 AND bot_id=$2 AND tg_blocked_at IS NOT NULL RETURNING 1",
            int(owner_id), int(bot_id)))
    except Exception as e:
        log.warning("tg_block_watch: отметка блокировки бота %s не снята: %s", bot_id, e)
        return False


# ── Плановая проверка ограничений ─────────────────────────────────────────────
#
# Сверка каналов (drift_detector) видит только то, что отдаёт карточка канала
# аккаунту-участнику: полную блокировку и ограничение на платформах. Скрытие
# из поиска (теневой бан) и блокировку бота с ещё живым токеном видно только
# снаружи — это умеет операция check_owned_restrictions (read-only: резолв,
# поиск с не связанного аккаунта, getMe по токену; /start боту не шлёт). Раньше
# её запускали только руками, поэтому владелец узнавал о таких ограничениях,
# лишь когда сам догадывался проверить. Теперь она ставится раз в сутки на
# каждого владельца, у кого есть каналы или боты, и молчит, если не нашла нового.

SCHEDULED_CHECK_EVERY_HOURS = 24
_SCHEDULE_TICK_S = 3600
# Сколько владельцев ставить за один тик: проверка ходит в Telegram аккаунтами
# флота, сотня проверок одновременно — лишняя нагрузка на ту же очередь.
_SCHEDULE_PER_TICK = 25

_DUE_OWNERS_SQL = """
WITH owners AS (
    SELECT DISTINCT owner_id FROM managed_channels
    UNION
    SELECT DISTINCT added_by FROM managed_bots
     WHERE is_active AND deleted_at IS NULL
)
SELECT o.owner_id FROM owners o
 WHERE NOT EXISTS (
        SELECT 1 FROM operation_queue q
         WHERE q.owner_id = o.owner_id AND q.op_type = 'check_owned_restrictions'
           AND (q.status IN ('pending', 'running', 'paused')
                OR q.created_at > now() - make_interval(hours => $1)))
 ORDER BY o.owner_id
 LIMIT $2
"""


async def schedule_due_checks(pool: asyncpg.Pool) -> int:
    """Поставить плановую проверку тем, у кого её не было за сутки. Возвращает число."""
    try:
        rows = await pool.fetch(_DUE_OWNERS_SQL, SCHEDULED_CHECK_EVERY_HOURS,
                                _SCHEDULE_PER_TICK)
    except Exception as e:
        log.warning("tg_block_watch: выборка владельцев для проверки не удалась: %s", e)
        return 0
    queued = 0
    for r in rows or []:
        owner_id = int(r["owner_id"])
        # Тариф проверяем САМИ и до постановки: submit для владельца без
        # подписки выдал бы пробный период или списал бесплатную квоту — то есть
        # фоновая проверка потратила бы то, что владелец не тратил.
        try:
            from bot.utils.subscription import require_plan
            if not await require_plan(pool, owner_id, "starter"):
                continue
        except Exception as e:
            log.debug("tg_block_watch: тариф владельца %s не проверен: %s", owner_id, e)
            continue
        try:
            total = int(await pool.fetchval(
                "SELECT (SELECT COUNT(DISTINCT channel_id) FROM managed_channels "
                "         WHERE owner_id=$1) + "
                "       (SELECT COUNT(*) FROM managed_bots WHERE added_by=$1 "
                "         AND is_active AND deleted_at IS NULL)", owner_id) or 0)
            if not total:
                continue
            from services import operation_bus
            await operation_bus.submit(
                pool, owner_id, "check_owned_restrictions",
                {"owner_id": owner_id, "scheduled": True},
                total_items=total, label="Плановая проверка ограничений")
            queued += 1
        except PermissionError:
            continue
        except Exception as e:
            log.warning("tg_block_watch: плановая проверка владельца %s не поставлена: %s",
                        owner_id, e)
    if queued:
        log.info("tg_block_watch: поставлено плановых проверок ограничений: %d", queued)
    return queued


async def run_scheduled_checks(pool: asyncpg.Pool) -> None:
    """Фоновый цикл плановых проверок (main.py, под присмотром _resilient)."""
    import asyncio
    while True:
        try:
            await schedule_due_checks(pool)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("tg_block_watch: тик плановых проверок упал")
        await asyncio.sleep(_SCHEDULE_TICK_S)
