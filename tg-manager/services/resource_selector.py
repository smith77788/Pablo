"""Resource Selector — unified account and proxy selection mechanism.

Replaces three competing patterns:
  1. _get_active_accounts() from op_helpers — returns all without flood intelligence
  2. flood_engine.get_best_account() — returns single best account
  3. geo_router — isolated geo-specific selection

All systems should use this module instead of direct SQL queries on tg_accounts.

Usage:
    from services.resource_selector import select_account, select_accounts

    # Select single best account
    account = await select_account(pool, owner_id, action_type="invite")

    # Select multiple accounts for wave operations
    accounts = await select_accounts(pool, owner_id, count=5, action_type="strike")
"""

from __future__ import annotations

import logging
import time
from typing import Optional

import asyncpg

from services import account_status as _acc_status
from services import flood_engine

log = logging.getLogger(__name__)

# Серия неудачных проверок, после которой прокси считается мёртвым.
# Согласовано со сторожем прокси (proxy_watchdog.FAIL_STREAK_TO_ALERT): именно
# при этой серии владельцу сообщают о смерти прокси. Одна-две неудачи — моргание.
PROXY_DEAD_STREAK = 3


def _proxy_is_dead(row) -> bool:
    """Заведомо ли мёртв прокси этого аккаунта.

    Аккаунт без прокси мёртвым НЕ считается: работа с реального IP хоста —
    законный режим, а не поломка.
    """
    try:
        alive = row["proxy_alive"]
        streak = row["proxy_fail_streak"]
    except (KeyError, TypeError, IndexError):
        return False   # старая выборка без этих полей — не наше дело
    return alive is False and int(streak or 0) >= PROXY_DEAD_STREAK


def split_by_dead_proxy(rows: list) -> tuple[list, list]:
    """Разделить аккаунты на пригодные и «сидящие на мёртвом прокси».

    Разрыв, который это закрывает: единая дверь выбора аккаунтов не смотрела на
    живость прокси вообще. Аккаунт, чей прокси перестал отвечать, продолжал
    попадать в КАЖДУЮ операцию; каждая попытка падала сетевой ошибкой, съедала
    слот и попадала в отчёт как ошибка аккаунта. Снаружи это выглядит как
    «аккаунты сломались», и человек идёт чинить аккаунты — самое дорогое, что
    у него есть, — вместо замены дешёвого прокси.
    """
    usable, blocked = [], []
    for r in rows:
        (blocked if _proxy_is_dead(r) else usable).append(r)
    return usable, blocked


async def select_account(
    pool: asyncpg.Pool,
    owner_id: int,
    action_type: str = "default",
    *,
    exclude_ids: list[int] | None = None,
    pool_name: str | None = None,
    tags: list[str] | None = None,
    min_trust_score: float | None = None,
) -> dict | None:
    """Выбрать один лучший аккаунт с учётом flood-состояния и risk score.

    Делегирует в flood_engine.get_best_account() — централизованный алгоритм
    выбора аккаунта с учётом: trust_score, cooldown_until, consecutive floods,
    in-memory risk_score, action delays.
    """
    return await flood_engine.get_best_account(
        pool=pool,
        owner_id=owner_id,
        action_type=action_type,
        exclude_ids=exclude_ids,
        pool_name=pool_name,
        tags=tags,
        min_trust_score=min_trust_score,
    )


async def select_accounts(
    pool: asyncpg.Pool,
    owner_id: int,
    count: int,
    action_type: str = "default",
    *,
    exclude_ids: list[int] | None = None,
    pool_name: str | None = None,
    tags: list[str] | None = None,
    min_trust_score: float | None = None,
) -> list[dict]:
    """Выбрать N лучших аккаунтов для операции (например, для нескольких волн Strike).

    Каждый следующий аккаунт выбирается из оставшихся с учётом flood-состояния.
    Уже выбранные аккаунты исключаются через exclude_ids.
    """
    selected: list[dict] = []
    excluded = list(exclude_ids or [])

    for _ in range(count):
        acc = await flood_engine.get_best_account(
            pool=pool,
            owner_id=owner_id,
            action_type=action_type,
            exclude_ids=excluded,
            pool_name=pool_name,
            tags=tags,
            min_trust_score=min_trust_score,
        )
        if acc is None:
            break
        selected.append(acc)
        excluded.append(acc["id"])

    log.debug(
        "resource_selector.select_accounts: owner=%d requested=%d got=%d action=%s",
        owner_id,
        count,
        len(selected),
        action_type,
    )
    return selected


async def select_for_wave(
    pool: asyncpg.Pool,
    owner_id: int,
    wave_size: int,
    wave_num: int = 0,
    action_type: str = "strike",
    *,
    exclude_ids: list[int] | None = None,
    pool_name: str | None = None,
    tags: list[str] | None = None,
    min_trust_score: float | None = None,
) -> list[dict]:
    """Выбрать аккаунты для конкретной волны операции.

    wave_num учитывается для ротации — в каждой волне используются свежие аккаунты.
    """
    accs = await select_accounts(
        pool=pool,
        owner_id=owner_id,
        count=wave_size,
        action_type=action_type,
        exclude_ids=exclude_ids,
        pool_name=pool_name,
        tags=tags,
        min_trust_score=min_trust_score,
    )
    log.info(
        "resource_selector: wave=%d size=%d got=%d accs action=%s owner=%d",
        wave_num,
        wave_size,
        len(accs),
        action_type,
        owner_id,
    )
    return accs


async def select_all_active(
    pool: asyncpg.Pool,
    owner_id: int,
    *,
    include_ids: list[int] | None = None,
    pool_name: str | None = None,
    tags: list[str] | None = None,
    respect_cooldown: bool = True,
    action_type: str = "default",
    min_trust_score: float | None = None,
    respect_daily_budget: bool = False,
    respect_quarantine: bool = True,
    geo_country: str | None = None,
    op_class: str | None = None,
) -> list[asyncpg.Record]:
    """Вернуть все активные аккаунты (аналог _get_active_accounts, но с опцией фильтра cooldown).

    Используется когда нужны все аккаунты, а не один лучший.
    Для bulk-операций без flood-ранжирования.

    include_ids: если указан — вернуть только эти аккаунты (пользователь выбрал конкретные).
    respect_daily_budget: исключить аккаунты, исчерпавшие дневной бюджет действий
        (долговечность). Если исчерпали ВСЕ — возвращаем пусто: лимит соблюдается.
    respect_quarantine: исключить аккаунты под карантином риск-пульса. False —
        только для ЗАГРУЗКИ (наполнения пула сессий), где отбор делается при
        раздаче, а не здесь; для действия всегда True.
    op_class: класс операции по риску (`account_clearance.OP_*`). Не задан —
        берётся из `action_type`; не размечен и он — прежнее поведение.
        Размеченный класс пускает в работу ограниченные аккаунты там, где их
        состояние это позволяет: спам-блок — в просмотры, реакции, вступление
        и выход; карантин — в тихие действия; прогрев закрыт для рискованных.
    """
    from services import account_clearance as _clear

    _cls = op_class if op_class is not None else _clear.op_class_for(action_type)
    conditions = ["a.owner_id=$1", "a.is_active=TRUE", "a.session_str IS NOT NULL",
                  "BTRIM(a.session_str, CHR(9)||CHR(10)||CHR(13)||' ') <> ''",
                  # Мёртвые по статусу не годятся для действия. Раньше bulk-
                  # исполнители несли этот фильтр каждый у себя; после переноса
                  # выбора в единую дверь он обязан быть здесь, иначе миграция
                  # молча ослабила бы защиту (взяли бы banned с is_active=TRUE).
                  # Набор мёртвых статусов — из единственного места
                  # (`account_status.DEAD_STATUSES`), иначе он разъезжается с
                  # риск-пульсом и экраном флота: так `spamblock` однажды уже
                  # считался «здоровым» на щитке.
                  #
                  # Под размеченный класс операции набор сужается допуском
                  # (`account_clearance`): спам-блок годится для просмотров и
                  # реакций, но не для ЛС. Потерянные и отозванные не берёт
                  # ни один класс.
                  "COALESCE(a.acc_status, 'active') NOT IN ("
                  + (_clear.sql_excluded_statuses(_cls) if _cls is not None
                     else _acc_status.sql_dead_list()) + ")"]
    params: list = [owner_id]

    if respect_cooldown:
        conditions.append("(a.cooldown_until IS NULL OR a.cooldown_until < NOW())")

    if include_ids is not None:
        # Различаем None (все аккаунты) и [] (никого): пустой список — это
        # «выбранных нет», и вернуть надо ПУСТО, а не весь флот. Иначе операция
        # на выбранных аккаунтах молча раскатилась бы по всему флоту.
        params.append(include_ids)
        conditions.append(f"a.id = ANY(${len(params)})")

    if pool_name is not None:
        params.append(pool_name)
        conditions.append(f"a.pool=${len(params)}")

    if tags:
        params.append(tags)
        conditions.append(f"a.tags @> ${len(params)}::text[]")

    if geo_country:
        # Гео-изоляция: только аккаунты, чей активный прокси в этой стране.
        # Условие на p.geo_country делает LEFT JOIN фактически INNER (без прокси
        # в стране — не проходит), что и нужно гео-выбору.
        params.append(geo_country)
        conditions.append(f"UPPER(p.geo_country) = UPPER(${len(params)})")

    min_trust = (
        flood_engine.min_trust_for_action(action_type)
        if min_trust_score is None
        else min_trust_score
    )
    if min_trust > 0:
        params.append(min_trust)
        conditions.append(f"COALESCE(a.trust_score, 0) >= ${len(params)}")

    where = " AND ".join(conditions)
    rows = await pool.fetch(
        f"""SELECT a.id, a.owner_id, a.tg_user_id, a.phone, a.first_name, a.username, a.session_str, a.is_active,
                   a.device_model, a.system_version, a.app_version,
                   a.lang_code, a.system_lang_code, a.proxy_id, a.cf_relay_url,
                   a.tags, a.pool, a.labels, a.warnings, a.project,
                   a.trust_score, a.cooldown_until, a.is_premium,
                   COALESCE(a.acc_status, 'active') AS acc_status,
                   p.proxy_url, p.geo_country,
                   p.is_alive AS proxy_alive,
                   COALESCE(p.consecutive_failures, 0) AS proxy_fail_streak
            FROM tg_accounts a
            LEFT JOIN user_proxies p ON p.id = a.proxy_id AND p.is_active = TRUE
            WHERE {where}
            -- is_premium — ВТОРОЙ ключ, после trust_score (не вместо него):
            -- платные аккаунты статистически реже боты и имеют выше лимиты, но
            -- это неподтверждённый платформой сигнал, а не измеренный факт как
            -- trust_score. NULLS LAST — «не проверяли» не хуже «не premium».
            ORDER BY a.trust_score DESC NULLS LAST, a.is_premium DESC NULLS LAST, a.added_at""",
        *params,
    )

    # Локальная пауза Telegram уже может действовать, пока запись в БД ещё
    # идёт или не удалась. Действия должны уважать обе копии паузы.
    if respect_cooldown:
        rows = [r for r in rows if not flood_engine.is_account_cooling(int(r["id"]))]

    # Аккаунты на заведомо мёртвом прокси убираем: сеть до Telegram у них нет,
    # каждая попытка — гарантированная ошибка. Но если так выглядит ВЕСЬ флот,
    # операцию не рушим (иначе это читается как «аккаунтов нет», что неверно и
    # уводит человека не туда) — работаем и предупреждаем. (Дневной бюджет ниже
    # устроен иначе: это лимит, и исчерпанный у всех он обязан соблюдаться.)
    if rows:
        _usable, _dead = split_by_dead_proxy(rows)
        if _dead and _usable:
            log.info(
                "select_all_active: пропущено %d аккаунтов на мёртвых прокси "
                "(owner=%d)", len(_dead), owner_id,
            )
            rows = _usable
        elif _dead and not _usable:
            log.warning(
                "select_all_active: у ВСЕХ %d аккаунтов прокси не отвечает "
                "(owner=%d) — операция пойдёт, но упадёт по сети: замените прокси",
                len(_dead), owner_id,
            )

    # Карантин риск-пульса — в ЭТОЙ двери, а не у каждого исполнителя.
    #
    # ЧТО ЛОМАЛОСЬ. Мёртвые статусы и кулдаун сюда уже переехали (см. условия
    # выше), а карантин остался «ручным»: каждый исполнитель должен был сам
    # позвать _filter_quarantined_accounts ПОСЛЕ выбора. Двадцать восемь позвали,
    # остальные — нет, и дверь честно отдавала им аккаунт с подтверждённым
    # свежим ограничением. Среди забывших — phone_check, в собственном
    # комментарии которого написано «ImportContacts — одна из самых баноопасных
    # операций Telegram»; он берёт аккаунт через select_account_rotated, то есть
    # через эту же дверь. Защита, которую нужно не забыть позвать, — это не
    # защита, а соглашение.
    #
    # Для допуска к действию не возвращаем карантинные аккаунты даже если
    # здоровых не осталось. Сбой повторного чтения тоже не даёт разрешения.
    # Явно разрешённые политикой тихие операции сохраняют свой допуск.
    if respect_quarantine and rows and not _clear.quarantine_allows(_cls):
        try:
            from services import infra_memory as _infra_mem

            _quar = await _infra_mem.quarantined_accounts(
                pool, [int(r["id"]) for r in rows], strict=True)
        except Exception:
            log.warning("select_all_active: карантин не проверен (owner=%d); выбор остановлен",
                        owner_id, exc_info=True)
            return []
        if _quar:
            _kept = [r for r in rows if int(r["id"]) not in _quar]
            if _kept:
                log.info("select_all_active: пропущено %d аккаунтов в карантине (owner=%d)",
                         len(rows) - len(_kept), owner_id)
            else:
                log.warning("select_all_active: все %d аккаунтов в карантине (owner=%d); "
                            "выбор остановлен", len(rows), owner_id)
            rows = _kept

    # Сообщения в группах: аккаунт со спам-блоком годится, пока Telegram не
    # закрыл ему ещё и публичные группы — такой признак держит допуск.
    if _cls == _clear.OP_GROUP_MESSAGE and rows:
        _sb = [int(r["id"]) for r in rows if str(r["acc_status"] or "") == "spamblock"]
        if _sb:
            try:
                _glim = await _clear.groups_limited_accounts(pool, _sb, strict=True)
            except Exception:
                # Не подтверждён допуск именно уже ограниченных аккаунтов.
                # Не назначаем их: сбой проверки не снимает ограничение Telegram.
                log.warning(
                    "select_all_active: не удалось проверить допуск к групповым сообщениям "
                    "(owner=%d); пропущено аккаунтов с ограничением: %d", owner_id, len(_sb),
                    exc_info=True,
                )
                _glim = set(_sb)
            rows = [r for r in rows if int(r["id"]) not in _glim]

    if respect_daily_budget and rows:
        try:
            from services import account_budget
            ids = [int(r["id"]) for r in rows]
            within, over = await account_budget.filter_within_budget(pool, ids)
            if within and over:
                within_set = set(within)
                rows = [r for r in rows if int(r["id"]) in within_set]
            elif over and not within:
                # Все исчерпали лимит — работать некем. Раньше здесь возвращали
                # ВЕСЬ флот «с предупреждением в лог», то есть лимит переставал
                # действовать ровно тогда, когда он нужнее всего: выжатые
                # аккаунты шли в работу дальше. Пусто → исполнитель отложит
                # операцию, как при занятом флоте.
                log.warning(
                    "select_all_active: ВСЕ %d аккаунтов исчерпали дневной бюджет "
                    "действий — операция не получит аккаунтов (owner=%d)",
                    len(over), owner_id,
                )
                rows = []
        except Exception:
            log.debug("select_all_active: budget filter failed", exc_info=True)

    return rows


async def record_flood(
    pool: asyncpg.Pool,
    account_id: int,
    wait_seconds: int,
    action_type: str = "default",
    operation_id: Optional[int] = None,
) -> float:
    """Записать FloodWait в flood_engine и БД. Возвращает реальное cooldown-время."""
    return await flood_engine.record_flood(
        pool=pool,
        account_id=account_id,
        wait_seconds=wait_seconds,
        action_type=action_type,
        operation_id=operation_id,
    )


async def record_success(account_id: int, action_type: str = "default") -> None:
    """Записать успешное действие в flood_engine (снижает risk_score)."""
    await flood_engine.record_success(account_id=account_id, action_type=action_type)


def get_risk_summary(account_ids: list[int]) -> dict[int, dict]:
    """Получить сводку рисков для списка аккаунтов (из in-memory состояния)."""
    return flood_engine.get_risk_summary(account_ids)


def is_cooling(account_id: int) -> bool:
    """Проверить, находится ли аккаунт в cooldown."""
    return flood_engine.is_account_cooling(account_id)


def cooldown_seconds(account_id: int) -> float:
    """Сколько секунд осталось до готовности аккаунта."""
    return flood_engine.seconds_until_ready(account_id)


# ── Account Rotation (ротация аккаунтов) ─────────────────────────────────────
# Smart selection с учётом load balancing и trust_score.

# Usage tracking: account_id → {total_ops, last_used, success_rate}
_account_usage: dict[int, dict] = {}


async def select_account_rotated(
    pool: asyncpg.Pool,
    owner_id: int,
    action_type: str = "default",
    *,
    exclude_ids: list[int] | None = None,
    pool_name: str | None = None,
    tags: list[str] | None = None,
) -> dict | None:
    """Select best account with load balancing.
    
    Balances between:
    - trust_score (higher = better)
    - usage count (lower = better, avoid overusing one account)
    - cooldown status (cooling accounts skipped)
    - success rate (higher = better)
    """
    candidates = await select_all_active(
        pool, owner_id,
        pool_name=pool_name, tags=tags,
        action_type=action_type,
        respect_cooldown=True,
    )
    if not candidates:
        return None
    
    # Filter excluded
    if exclude_ids:
        candidates = [c for c in candidates if c["id"] not in exclude_ids]
    if not candidates:
        return None
    
    # Score each candidate
    scored = []
    for acc in candidates:
        usage = _account_usage.get(acc["id"], {})
        trust = float(acc.get("trust_score") or 0.5)
        ops_done = usage.get("total_ops", 0)
        success_rate = usage.get("success_rate", 1.0)
        
        # Score formula: trust * 0.4 + (1 - usage_penalty) * 0.3 + success_rate * 0.3
        usage_penalty = min(ops_done / 100, 1.0)  # Normalize to 0-1
        score = trust * 0.4 + (1 - usage_penalty) * 0.3 + success_rate * 0.3
        
        scored.append((score, acc))
    
    # Sort by score descending
    scored.sort(key=lambda x: -x[0])
    
    best_acc = scored[0][1]
    _record_account_usage(best_acc["id"], True)
    
    log.debug(
        "resource_selector.select_account_rotated: owner=%d selected=%d score=%.2f action=%s",
        owner_id, best_acc["id"], scored[0][0], action_type,
    )
    return dict(best_acc)


def _record_account_usage(account_id: int, success: bool) -> None:
    """Record account usage for load balancing."""
    usage = _account_usage.setdefault(account_id, {
        "total_ops": 0, "successes": 0, "last_used": 0
    })
    usage["total_ops"] += 1
    if success:
        usage["successes"] += 1
    usage["last_used"] = time.time()
    # Update success rate
    total = usage["total_ops"]
    usage["success_rate"] = usage["successes"] / total if total > 0 else 1.0


def get_account_usage_summary(account_ids: list[int]) -> dict[int, dict]:
    """Get usage summary for accounts."""
    return {
        aid: _account_usage.get(aid, {"total_ops": 0, "success_rate": 1.0})
        for aid in account_ids
    }
