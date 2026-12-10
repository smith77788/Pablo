"""Background service: compute and maintain account trust scores.

Features:
  - Recalculates trust_score every 30 min
  - Auto-rotation: automatically sets cooldowns for low-trust accounts (every 6h)
  - Expires cooldowns, decays flood counts
  - Writes trust_score history snapshots

Usage:
    from services.trust_engine import run

    # Starts the background trust calculation loop
    await run(pool, bot)
"""

from __future__ import annotations
import asyncio
import logging
from datetime import datetime, timedelta, timezone

import asyncpg

from services.account_manager import effective_account_status
from services.logger import log_exc_swallow
from services import account_status as _acc_status
from services.trust_score_view import (
    COOLDOWN_MAX, RESTRICTED_MAX, trust_neutral_pause_sql, trust_score_state_sql, trust_score_valid_sql,
)

log = logging.getLogger(__name__)

_INTERVAL = 1800  # recalculate every 30 min
_COOLDOWN_HOURS = 2  # cooldown after flood event
_FLOOD_PENALTY = 0.15  # score penalty per flood in last 7 days
_AGE_BONUS_PER_DAY = 0.005
_AGE_BONUS_CAP = 0.30

# Auto-rotation thresholds
_ROTATE_CRITICAL_THRESHOLD = 0.3  # trust < 0.3 → 72h cooldown
_ROTATE_LOW_THRESHOLD = 0.6  # trust 0.3–0.6 → 24h cooldown
_ROTATE_CRITICAL_HOURS = 72
_ROTATE_LOW_HOURS = 24
_ROTATE_INTERVAL_CYCLES = 12  # every 12 cycles (6 hours)


async def _recalculate_scores(pool: asyncpg.Pool) -> None:
    """Recalculate trust_score for all active accounts and persist history snapshot."""
    rows = await pool.fetch(f"""
        SELECT id, owner_id,
               EXTRACT(EPOCH FROM (NOW() - added_at))/86400 AS age_days,
               flood_count_7d,
               cooldown_until, trust_score, health_state_revision,
               {trust_neutral_pause_sql("")} AS trust_neutral_pause,
               COALESCE(acc_status, 'active') AS acc_status,
               (session_str IS NOT NULL AND session_str <> '') AS has_session
        FROM tg_accounts
        WHERE is_active = true
    """)
    scored = []
    for row in rows:
        if not row["has_session"] or _acc_status.is_effectively_dead(effective_account_status(
            row.get("acc_status"),
            has_session=bool(row.get("has_session")),
            is_active=True,
        )):
            continue
        neutral_pause = row["trust_neutral_pause"]
        flood_count = row["flood_count_7d"] or 0
        previous = row["trust_score"]
        age_bonus = min(
            _AGE_BONUS_CAP, float(row["age_days"] or 0) * _AGE_BONUS_PER_DAY
        )
        score = max(0.1, min(1.0, 1.0 + age_bonus - _FLOOD_PENALTY * flood_count))
        if neutral_pause:
            # The wait neither punishes nor recovers trust; independent
            # confirmed flood evidence still applies during the wait.
            if flood_count <= 0 or previous is None or not 0 <= previous <= 1:
                continue
            score = min(score, previous)
        elif row["cooldown_until"]:
            score = min(score, COOLDOWN_MAX)
        scored.append((
            row["id"], row["owner_id"], score,
            row["flood_count_7d"], row["cooldown_until"], row["trust_score"],
            row["health_state_revision"], neutral_pause,
        ))

    # One batch, but never overwrite a verdict after a new restriction,
    # a transfer, or a concurrent update of the input signals.
    if scored:
        await pool.execute(
            """UPDATE tg_accounts a SET trust_score = v.score
               FROM unnest($1::bigint[], $2::bigint[], $3::float8[],
                           $4::int[], $5::timestamptz[], $6::float8[], $7::bigint[], $8::bool[])
                    AS v(id, owner_id, score, floods, cooldown, previous_score, revision, neutral_pause)
               WHERE a.id = v.id AND a.owner_id = v.owner_id AND a.is_active
                 AND a.session_str IS NOT NULL AND a.session_str <> ''
                 AND a.flood_count_7d IS NOT DISTINCT FROM v.floods
                 AND a.cooldown_until IS NOT DISTINCT FROM v.cooldown
                 AND a.trust_score IS NOT DISTINCT FROM v.previous_score
                 AND a.health_state_revision IS NOT DISTINCT FROM v.revision
                 AND """ + trust_neutral_pause_sql("a") + """ = v.neutral_pause
                 AND NOT (""" + trust_score_state_sql("a") + """ IN ("""
            + _acc_status.sql_status_list(_acc_status.DEAD_STATUSES)
            + """))
                 AND a.trust_score IS DISTINCT FROM v.score""",
            *map(list, zip(*scored)),
        )

    # Корректируем trust для ограниченных аккаунтов, которые могли быть пересчитаны ранее
    try:
        # Наборы — из общего словаря, по тому, вернётся аккаунт или нет.
        # Литералы здесь расходились со словарём: доверие удалённого
        # (`deleted`) и замороженного аккаунта никто не опускал, и он оставался
        # в верху рейтинга доверия — то есть первым кандидатом везде, где
        # продукт выбирает «самых надёжных», и слагаемым в среднем доверии
        # флота, которое владелец читает как состояние дела.
        await pool.execute(
            f"""UPDATE tg_accounts
               SET trust_score = LEAST(COALESCE(trust_score, 1.0), {RESTRICTED_MAX})
               WHERE is_active = TRUE
                 AND {trust_score_state_sql("")} IN ("""
            + _acc_status.sql_status_list(
                _acc_status.RESTRICTED_STATUSES | _acc_status.SESSION_STATUSES)
            + f""")
                 AND COALESCE(trust_score, 1.0) > {RESTRICTED_MAX}"""
        )
        await pool.execute(
            f"""UPDATE tg_accounts
               SET trust_score = 0.0
               WHERE is_active = TRUE
                 AND {trust_score_state_sql("")} IN ("""
            + _acc_status.sql_status_list(_acc_status.LOST_STATUSES)
            + """)
                 AND trust_score IS DISTINCT FROM 0.0"""
        )
    except Exception as exc:
        log.debug("trust_engine: restricted account correction skipped: %s", exc)
        return

    # Read back the stored value after the caps. The calculated score may
    # have been stale or skipped. Bind the recorded owner at write time.
    if rows:
        try:
            await pool.execute(
                f"""INSERT INTO account_trust_history(account_id, owner_id, trust_score)
                   SELECT a.id, a.owner_id, a.trust_score
                   FROM tg_accounts a
                   JOIN unnest($1::bigint[], $2::bigint[]) AS observed(id, owner_id)
                     ON observed.id = a.id AND observed.owner_id = a.owner_id
                   WHERE a.is_active AND {trust_score_valid_sql("a")}
                     AND ((a.session_str IS NOT NULL AND a.session_str <> '')
                          OR {trust_score_state_sql("a")} IN ("""
                + _acc_status.sql_status_list(_acc_status.DEAD_STATUSES)
                + """))""",
                [row["id"] for row in rows],
                [row["owner_id"] for row in rows],
            )
        except Exception as exc:
            log.debug("trust_history insert skipped: %s", exc)


async def _release_expired_cooldowns(pool: asyncpg.Pool) -> None:
    """Clear cooldown_until for accounts whose cooldown has expired.

    Sets cooldown_cleared_at = NOW() so auto-rotate can apply a grace period
    before re-cooling the same account (preventing perpetual cooldown cycles).
    """
    await pool.execute("""
        UPDATE tg_accounts
        SET cooldown_until = NULL,
            cooldown_cleared_at = NOW()
        WHERE cooldown_until IS NOT NULL AND cooldown_until <= NOW()
    """)


async def _decay_flood_counts(pool: asyncpg.Pool) -> None:
    """Reset flood_count_7d for accounts whose last flood was > 7 days ago."""
    await pool.execute("""
        UPDATE tg_accounts
        SET flood_count_7d = 0
        WHERE flood_count_7d > 0
          AND (last_flood_at IS NULL OR last_flood_at < NOW() - INTERVAL '7 days')
    """)


async def _cleanup_old_history(pool: asyncpg.Pool) -> None:
    """Remove trust score history older than 30 days."""
    try:
        deleted = await pool.fetchval(
            "WITH d AS (DELETE FROM account_trust_history "
            "WHERE recorded_at < NOW() - INTERVAL '30 days' RETURNING 1) "
            "SELECT COUNT(*) FROM d"
        )
        if deleted:
            log.debug("trust_engine: cleaned %d old history rows", deleted)
    except Exception as exc:
        log.debug("trust_engine history cleanup skipped: %s", exc)


async def _auto_rotate(pool: asyncpg.Pool, bot=None) -> dict:
    """Автоматически ставит кулдауны аккаунтам с низким trust_score.

    Возвращает dict с количеством обработанных аккаунтов для логирования.
    Уведомляет владельцев через bot если передан.
    """
    from database.db import notify_if_enabled

    now = datetime.now(timezone.utc)
    result = {"critical": 0, "low": 0, "notified_owners": set()}

    # Аккаунты с критически низким trust — 72h кулдаун.
    # Grace-period condition: не переназначать кулдаун аккаунтам у которых кулдаун
    # только что истёк (cooldown_cleared_at < 7 дней назад), ЕСЛИ у них нет новых
    # флудов ПОСЛЕ того как кулдаун был снят. Это ломает цикл perpetual cooldown.
    critical_updated = await pool.execute(
        """UPDATE tg_accounts SET cooldown_until = $1
           WHERE is_active = TRUE
             AND trust_score < $2
             AND cooldown_until IS NULL
             AND (
                 -- Никогда не был в кулдауне — применяем
                 cooldown_cleared_at IS NULL
                 -- Флуды появились ПОСЛЕ того как кулдаун был снят — новый инцидент
                 OR (last_flood_at IS NOT NULL AND last_flood_at > cooldown_cleared_at)
                 -- Прошло достаточно времени для восстановления (7 дней = окно декея флудов)
                 OR cooldown_cleared_at < now() - INTERVAL '7 days'
             )""",
        now + timedelta(hours=_ROTATE_CRITICAL_HOURS),
        _ROTATE_CRITICAL_THRESHOLD,
    )
    # Аккаунты с низким trust — 24h кулдаун (те же grace-period условия)
    low_updated = await pool.execute(
        """UPDATE tg_accounts SET cooldown_until = $1
           WHERE is_active = TRUE
             AND trust_score >= $2 AND trust_score < $3
             AND cooldown_until IS NULL
             AND (
                 cooldown_cleared_at IS NULL
                 OR (last_flood_at IS NOT NULL AND last_flood_at > cooldown_cleared_at)
                 OR cooldown_cleared_at < now() - INTERVAL '7 days'
             )""",
        now + timedelta(hours=_ROTATE_LOW_HOURS),
        _ROTATE_CRITICAL_THRESHOLD,
        _ROTATE_LOW_THRESHOLD,
    )

    def _count(pg_result) -> int:
        try:
            return int(str(pg_result).split()[-1])
        except Exception:
            return 0

    crit_n = _count(critical_updated)
    low_n = _count(low_updated)
    result["critical"] = crit_n
    result["low"] = low_n

    if crit_n > 0 or low_n > 0:
        # Получаем per-owner счётчики — показываем каждому ТОЛЬКО его аккаунты
        owner_rows = await pool.fetch(
            """SELECT owner_id,
                      SUM(CASE WHEN trust_score < $1 THEN 1 ELSE 0 END)::int AS owner_crit,
                      SUM(CASE WHEN trust_score >= $1 AND trust_score < $2 THEN 1 ELSE 0 END)::int AS owner_low
               FROM tg_accounts
               WHERE is_active = TRUE
                 AND cooldown_until IS NOT NULL AND cooldown_until > now()
                 AND trust_score < $2
               GROUP BY owner_id""",
            _ROTATE_CRITICAL_THRESHOLD,
            _ROTATE_LOW_THRESHOLD,
        )
        for row in owner_rows:
            owner_id = row["owner_id"]
            owner_crit = row["owner_crit"] or 0
            owner_low = row["owner_low"] or 0
            result["notified_owners"].add(owner_id)
            if bot and (owner_crit > 0 or owner_low > 0):
                try:
                    await notify_if_enabled(
                        pool,
                        bot,
                        owner_id,
                        "flood_warning",
                        "🔄 <b>Авто-ротация аккаунтов</b>\n\n"
                        f"🔴 Критических (доверие &lt; {_ROTATE_CRITICAL_THRESHOLD}) → {_ROTATE_CRITICAL_HOURS}ч кулдаун: <b>{owner_crit}</b>\n"
                        f"🟡 Низкое доверие ({_ROTATE_CRITICAL_THRESHOLD}–{_ROTATE_LOW_THRESHOLD}) → {_ROTATE_LOW_HOURS}ч кулдаун: <b>{owner_low}</b>\n\n"
                        "Аккаунты не будут использоваться для операций до окончания кулдауна.\n"
                        "Доверие восстановится со временем при отсутствии операций.",
                        # Свой ключ: иначе сводка по ротации делит слот с
                        # предупреждением «мало активных аккаунтов», и одно из
                        # двух владелец не увидит.
                        dedup_key="trust_rotation",
                    )
                except Exception:
                    log_exc_swallow(
                        log, "Сбой notify_if_enabled в auto-rotate", owner_id=owner_id
                    )

        log.info(
            "trust_engine auto-rotate: %d critical (72h), %d low (24h), notified %d owners",
            crit_n,
            low_n,
            len(result["notified_owners"]),
        )

    return result


async def run(pool: asyncpg.Pool, bot=None) -> None:
    """Background loop: recalculate trust scores, auto-rotate, cleanup."""
    await asyncio.sleep(120)  # startup delay
    cycle = 0
    while True:
        try:
            await _release_expired_cooldowns(pool)
            await _decay_flood_counts(pool)
            await _recalculate_scores(pool)
            # Auto-rotate каждые 6 часов (12 циклов × 30min)
            if cycle % _ROTATE_INTERVAL_CYCLES == 0:
                await _auto_rotate(pool, bot)
            # Cleanup old history once per day (48 cycles × 30min = 24h)
            if cycle % 48 == 0:
                await _cleanup_old_history(pool)
            cycle += 1
            log.debug("trust_engine: scores updated (cycle %d)", cycle)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.exception("trust_engine error: %s", exc)
        await asyncio.sleep(_INTERVAL)
