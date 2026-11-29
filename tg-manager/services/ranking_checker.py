"""Background service: search ranking checker with observability pipeline.

Each (keyword × account) pair is an independent observation unit.
Results feed into the Search Observability & Change Detection System
(services/search_observer.py), which handles confirmation + alerting.

search_rankings table is still populated for the UI history display.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

import asyncpg
from aiogram import Bot

from database import db
from services.account_manager import search_in_telegram
from services.search_observer import canonicalize, process_search_result

log = logging.getLogger(__name__)

_INTERVAL = 3600  # background sweep every hour
_INTER_SEARCH_DELAY = 5  # seconds between searches (rate limit)


# ── Account selection ──────────────────────────────────────────────────────


async def _get_all_active_accounts(
    pool: asyncpg.Pool,
    owner_id: int,
) -> list[dict]:
    """Return trusted active accounts ordered by trust_score DESC.

    db.get_trusted_accounts — общая функция (используется не только здесь),
    поэтому фильтр по занятости накладываем тут, а не в ней: условие
    COALESCE(in_operation, FALSE) = FALSE отсеивает аккаунты, которых СЕЙЧАС
    держит операция — не тратим захват впустую. try_claim_account в вызывающем
    коде ниже — окончательный барьер (TOCTOU: аккаунт мог заняться уже после
    этой выборки).
    """
    rows = await db.get_trusted_accounts(pool, owner_id)
    return [dict(r) for r in rows if not (dict(r).get("in_operation") or False)]


async def checker_readiness(pool: asyncpg.Pool, owner_id: int) -> dict:
    """Пойдёт ли автопроверка позиций у этого владельца — и если нет, почему.

    Обход позиций (`run` раз в час и проверка по кнопке) требует доверенного
    активного аккаунта со живой сессией и вне кулдауна, и при его отсутствии
    КЛЮЧ ПРОПУСКАЕТСЯ МОЛЧА: в журнал уходит warning, а на экране остаётся «не
    проверено» — то же самое, что показывает ключ, добавленный минуту назад.
    Владелец читал «ещё не успели» там, где правда «проверять нечем».

    Условие берём из `_get_all_active_accounts`, то есть ровно то, по которому
    обход и выбирает аккаунт: второй список означал бы, что экран обещает
    проверку, которой не будет.
    """
    try:
        accounts = await _get_all_active_accounts(pool, owner_id)
    except Exception as exc:
        log.warning("checker_readiness owner=%s: %s", owner_id, exc)
        # Сбой выборки — не «аккаунтов нет»: врать в сторону «всё плохо» так же
        # неверно, как в сторону «всё хорошо».
        return {"ok": None, "free_accounts": None}
    return {"ok": bool(accounts), "free_accounts": len(accounts),
            "interval_hours": max(1, _INTERVAL // 3600)}


# ── On-demand check (called from ranking.py handler) ──────────────────────


async def check_bot_keywords(
    pool: asyncpg.Pool,
    bot_id: int,
    owner_id: int,
    bot: "Bot | None" = None,
) -> list[dict[str, Any]]:
    """Check all active keywords for a bot immediately.

    Returns list of { keyword, keyword_id, position, error }.
    Also feeds results into the observability pipeline.
    """
    bot_row = await pool.fetchrow(
        "SELECT username FROM managed_bots WHERE bot_id=$1 AND added_by=$2 AND is_active=TRUE",
        bot_id,
        owner_id,
    )
    if not bot_row:
        log.warning(
            "check_bot_keywords: bot %s not found for owner %s", bot_id, owner_id
        )
        return []

    bot_username = (bot_row["username"] or "").lower().lstrip("@")
    entity_id = canonicalize(bot_username)

    accounts = await _get_all_active_accounts(pool, owner_id)
    if not accounts:
        log.warning("check_bot_keywords: no active accounts for owner %s", owner_id)
        return []

    keywords = await pool.fetch(
        "SELECT id, keyword FROM tracked_keywords "
        "WHERE bot_id=$1 AND owner_id=$2 AND is_active=TRUE",
        bot_id,
        owner_id,
    )
    if not keywords:
        return []

    run_id = str(uuid.uuid4())
    results_out: list[dict[str, Any]] = []

    for kw in keywords:
        ui_position: int | None = None
        ui_error = True

        for account in accounts:
            try:
                search_results = await search_in_telegram(
                    account["session_str"], kw["keyword"], _acc=dict(account)
                )

                position: int | None = None
                for r in search_results:
                    if (
                        r.get("is_bot")
                        and canonicalize(r.get("username", "")) == entity_id
                    ):
                        position = r["position"]
                        break

                # Feed into observability pipeline (each account is independent)
                await process_search_result(
                    pool=pool,
                    run_id=run_id,
                    keyword_id=kw["id"],
                    account_id=account["id"],
                    keyword=kw["keyword"],
                    entity_id=entity_id,
                    results=search_results,
                    truncated=len(search_results) >= 20,
                )

                await db.update_tg_account_used(pool, account["id"], owner_id)
                log.debug(
                    "check_bot_keywords: kw=%r bot=%r position=%s account=%s",
                    kw["keyword"],
                    bot_username,
                    position,
                    account["id"],
                )

                # Use the first successful account's result for the UI ranking entry
                if ui_error:
                    ui_position = position
                    ui_error = False

                await asyncio.sleep(_INTER_SEARCH_DELAY)

            except Exception as exc:
                from telethon.errors import FloodWaitError

                if isinstance(exc, FloodWaitError):
                    wait = min(exc.seconds + 5, 120)
                    log.warning(
                        "check_bot_keywords FloodWait %ds kw=%r account=%s — sleeping",
                        wait,
                        kw["keyword"],
                        account["id"],
                    )
                    from database import db as _db

                    await _db.record_flood_event(
                        pool,
                        account["id"],
                        operation="ranking_check",
                        flood_seconds=exc.seconds if hasattr(exc, "seconds") else 0,
                    )
                    await asyncio.sleep(wait)
                else:
                    log.warning(
                        "check_bot_keywords: error for %r account=%s: %s",
                        kw["keyword"],
                        account["id"],
                        exc,
                    )

        # Write one UI history entry per keyword sweep
        if not ui_error:
            await pool.execute(
                "INSERT INTO search_rankings(keyword_id, bot_id, position) VALUES($1,$2,$3)",
                kw["id"],
                bot_id,
                ui_position,
            )
            # Also persist into position_history for Visibility Engine trends
            try:
                await pool.execute(
                    "INSERT INTO position_history(bot_id, keyword, position) VALUES($1,$2,$3)",
                    bot_id,
                    kw["keyword"],
                    ui_position,
                )
            except Exception as exc:
                log.debug("position_history insert skipped: %s", exc)
            # Check visibility alerts
            await _check_visibility_alerts(
                pool, bot_id, kw["keyword"], ui_position, owner_id, bot
            )

        results_out.append(
            {
                "keyword": kw["keyword"],
                "keyword_id": kw["id"],
                "position": ui_position,
                "error": ui_error,
            }
        )

    return results_out


# ── Background sweep ───────────────────────────────────────────────────────


async def _check_all(pool: asyncpg.Pool, bot: "Bot | None" = None) -> None:
    """Sweep all active keywords across all owners once."""
    keywords = await pool.fetch(
        """SELECT tk.id, tk.keyword, tk.bot_id, tk.owner_id, tk.notify_enabled,
                  mb.username AS bot_username
           FROM tracked_keywords tk
           JOIN managed_bots mb ON mb.bot_id = tk.bot_id
           WHERE tk.is_active = true"""
    )
    if not keywords:
        log.debug("ranking_checker: no active keywords")
        return

    log.info("ranking_checker: sweeping %d keywords", len(keywords))
    run_id = str(uuid.uuid4())

    for kw in keywords:
        accounts = await _get_all_active_accounts(pool, kw["owner_id"])
        if not accounts:
            log.warning(
                "ranking_checker: no active accounts for owner=%s kw=%r — skipping",
                kw["owner_id"],
                kw["keyword"],
            )
            continue

        bot_username = (kw["bot_username"] or "").lower().lstrip("@")
        entity_id = canonicalize(bot_username)
        ui_position: int | None = None
        ui_written = False

        for account in accounts:
            from services import op_worker
            acc_id = int(account["id"])
            # Живая сессия аккаунта — тот же ресурс, что и у операций/прогрева.
            # Без атомарного захвата фоновая проверка позиций могла бы
            # коннектиться к аккаунту РОВНО тогда, когда его держит операция —
            # два коннекта на одном auth-key = AUTH_KEY_DUPLICATED.
            if not await op_worker.try_claim_account(acc_id):
                log.debug("ranking_checker: account %s busy, skipping this round", acc_id)
                continue
            try:
                try:
                    search_results = await search_in_telegram(
                        account["session_str"], kw["keyword"], _acc=dict(account)
                    )

                    position: int | None = None
                    for r in search_results:
                        if (
                            r.get("is_bot")
                            and canonicalize(r.get("username", "")) == entity_id
                        ):
                            position = r["position"]
                            break

                    # Observability pipeline — each account is an independent observation
                    await process_search_result(
                        pool=pool,
                        run_id=run_id,
                        keyword_id=kw["id"],
                        account_id=account["id"],
                        keyword=kw["keyword"],
                        entity_id=entity_id,
                        results=search_results,
                        truncated=len(search_results) >= 20,
                    )

                    await db.update_tg_account_used(pool, account["id"], kw["owner_id"])
                    log.debug(
                        "ranking_checker: kw=%r bot=%r position=%s account=%s",
                        kw["keyword"],
                        bot_username,
                        position,
                        account["id"],
                    )

                    # Use first successful account for the UI history entry
                    if not ui_written:
                        ui_position = position
                        ui_written = True

                    await asyncio.sleep(_INTER_SEARCH_DELAY)

                except Exception as exc:
                    from telethon.errors import FloodWaitError

                    if isinstance(exc, FloodWaitError):
                        wait = min(exc.seconds + 5, 120)
                        log.warning(
                            "ranking_checker FloodWait %ds kw=%r account=%s — sleeping",
                            wait,
                            kw["keyword"],
                            account["id"],
                        )
                        from database import db as _db

                        await _db.record_flood_event(
                            pool,
                            account["id"],
                            operation="ranking_check",
                            flood_seconds=exc.seconds if hasattr(exc, "seconds") else 0,
                        )
                        await asyncio.sleep(wait)
                    else:
                        log.warning(
                            "ranking_checker: error for kw=%r (id=%s) account=%s: %s",
                            kw["keyword"],
                            kw["id"],
                            account["id"],
                            exc,
                        )
            finally:
                await op_worker.release_accounts([acc_id])

        if ui_written:
            await pool.execute(
                "INSERT INTO search_rankings(keyword_id, bot_id, position) VALUES($1,$2,$3)",
                kw["id"],
                kw["bot_id"],
                ui_position,
            )
            # Also persist into position_history for Visibility Engine trends
            try:
                await pool.execute(
                    "INSERT INTO position_history(bot_id, keyword, position) VALUES($1,$2,$3)",
                    kw["bot_id"],
                    kw["keyword"],
                    ui_position,
                )
            except Exception as exc:
                log.debug("position_history insert skipped: %s", exc)
            # Check visibility alerts
            await _check_visibility_alerts(
                pool, kw["bot_id"], kw["keyword"], ui_position, kw["owner_id"], bot
            )


# ── Visibility alert checker ───────────────────────────────────────────────


async def _check_visibility_alerts(
    pool: asyncpg.Pool,
    bot_id: int,
    keyword: str,
    position: int | None,
    owner_id: int,
    bot: "Bot | None" = None,
) -> None:
    """Send alert to bot owner if position crossed drop/rise thresholds."""
    if position is None:
        return
    try:
        row = await pool.fetchrow(
            "SELECT drop_threshold, rise_threshold, alerts_enabled, "
            "       COALESCE(auto_reoptimize, FALSE) AS auto_reoptimize "
            "FROM visibility_alert_settings WHERE owner_id=$1",
            owner_id,
        )
    except Exception:
        return

    if not row or not row["alerts_enabled"]:
        return

    drop_thr: int = row["drop_threshold"] or 10
    rise_thr: int = row["rise_threshold"] or 5
    auto_reoptimize: bool = bool(row["auto_reoptimize"])

    # Fetch previous position from position_history (second-to-last entry)
    try:
        prev_row = await pool.fetchrow(
            """SELECT position FROM position_history
               WHERE bot_id=$1 AND keyword=$2
               ORDER BY checked_at DESC
               LIMIT 1 OFFSET 1""",
            bot_id,
            keyword,
        )
        prev_pos: int | None = prev_row["position"] if prev_row else None
    except Exception:
        return

    if prev_pos is None:
        return  # no history to compare against

    dropped_below = position > drop_thr and (
        prev_pos <= drop_thr or position > prev_pos
    )
    rose_above = position <= rise_thr and (prev_pos > rise_thr or position < prev_pos)

    if not (dropped_below or rose_above):
        return

    # Fetch bot username for the alert message
    try:
        bot_row = await pool.fetchrow(
            "SELECT username FROM managed_bots WHERE bot_id=$1 LIMIT 1", bot_id
        )
        bot_label = (
            f"@{bot_row['username']}"
            if bot_row and bot_row["username"]
            else f"bot#{bot_id}"
        )
    except Exception:
        bot_label = f"bot#{bot_id}"

    if dropped_below:
        msg = (
            f"⚠️ <b>Visibility Alert</b>\n\n"
            f"Бот {bot_label} — ключевое слово «{keyword}»\n"
            f"Позиция упала до #{position} (была #{prev_pos})\n"
            f"Порог: #{drop_thr}"
        )
        # Авто-переоптимизация (opt-in): на падении генерируем рекомендацию по
        # имени/описанию бота, где всплывает просевший ключ. НЕ применяем —
        # только предлагаем; применение в один клик из мини-аппа.
        if auto_reoptimize:
            try:
                from services import bot_reoptimizer

                sugg = await bot_reoptimizer.generate_and_store(
                    pool, owner_id, bot_id, keyword
                )
                if sugg:
                    reopt_line = "\n\n🔄 <b>Готова рекомендация по переоптимизации:</b>"
                    if sugg.get("changed_name"):
                        reopt_line += f"\n• Имя → «{sugg['name']}»"
                    if sugg.get("changed_desc"):
                        reopt_line += f"\n• Описание → «{sugg['short_desc']}»"
                    reopt_line += "\nПрименить одним кликом в разделе SEO."
                    msg += reopt_line
            except Exception as exc:
                log.warning("auto-reoptimize failed bot=%s kw=%r: %s", bot_id, keyword, exc)
    else:
        msg = (
            f"🎉 <b>Visibility Alert</b>\n\n"
            f"Бот {bot_label} — ключевое слово «{keyword}»\n"
            f"Позиция поднялась до #{position} (была #{prev_pos})\n"
            f"Порог роста: #{rise_thr}"
        )

    try:
        await db.notify_if_enabled(pool, bot, owner_id, "position_change", msg)
    except Exception as exc:
        log.warning("_check_visibility_alerts send error: %s", exc)


async def run(pool: asyncpg.Pool, bot: Bot) -> None:
    """Background loop: sweep all keywords every hour."""
    await asyncio.sleep(60)  # startup delay
    while True:
        try:
            await _check_all(pool, bot)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.exception("ranking_checker._check_all error: %s", exc)
        await asyncio.sleep(_INTERVAL)
