"""Захват аккаунтов под операции и фон: продление и сверка аренды, ожидание фоновых держателей, совместная работа операций на аккаунте, перебалансировка.

Перенесено из services/op_worker.py без изменений логики (R7). Общие помощники
ядра берутся как _w.<имя> во время вызова, поэтому подмены в тестах
(monkeypatch op_worker.X) действуют как раньше.
"""
from __future__ import annotations

import asyncio
import asyncpg
import json
import time


async def _claim_confirmed_background_lease(pool, owner_id: int, account_id: int, start) -> bool:
    if (not pool or pool is not _w._db_pool or _w._shutting_down
            or type(owner_id) is not int or not 0 < owner_id < 2**63
            or type(account_id) is not int or not 0 < account_id < 2**63):
        return False
    try:
        # Existing reconciliation and renewal use local snapshots. Do not
        # create a new daily grant between their snapshot and DB mutation.
        async with asyncio.timeout(0.2):
            async with _w._daily_lease_snapshot_gate:
                async with _w._accounts_lock:
                    if (account_id in _w._accounts_in_use or account_id in _w._daily_provisional_leases
                            or account_id in _w._daily_releases_in_flight
                            or account_id in _w._daily_uncertain_releases or _w._daily_uncertain_release_overflow
                            or sum(t.exclusive_pool is None for t in _w._daily_provisional_leases.values())
                            >= _w._MAX_DAILY_PROVISIONALS):
                        return False
                    ticket = _w._DailyProvisionalLease(asyncio.create_task(start()))
                    _w._accounts_in_use.add(account_id)
                    _w._daily_provisional_leases[account_id] = ticket
    except TimeoutError:
        return False
    try:
        # A cancelled waiter must never open a client. Let the transaction reach
        # an observable boundary rather than initiating a competing release.
        granted = await asyncio.shield(ticket.task)
        async with _w._accounts_lock:
            if _w._daily_provisional_leases.get(account_id) is not ticket:
                return False
            if ticket.abandoned or granted is None or _w._shutting_down or pool is not _w._db_pool:
                ticket.abandoned = True
                return False
            _w._daily_provisional_leases.pop(account_id)
            if not granted:
                _w._accounts_in_use.discard(account_id)
            return bool(granted)
    except asyncio.CancelledError:
        ticket.abandoned = True
        raise
    except Exception as exc:
        ticket.abandoned = True
        _w.log.warning("Unexpected background reservation error (%s)", type(exc).__name__)
        return False


async def _reap_daily_provisionals(pool) -> None:
    """Reap abandoned tickets; release only exact, confirmed unused health leases."""
    async with _w._accounts_lock:
        resolved = {
            aid: ticket for aid, ticket in _w._daily_provisional_leases.items()
            if ticket.abandoned and ticket.task.done()
            and (ticket.exclusive_pool is None or ticket.exclusive_pool is pool)
        }
    if not resolved:
        return
    clear = set()
    inspect = []
    unused = {}
    for aid, ticket in resolved.items():
        try:
            outcome = ticket.task.result()
        except (asyncio.CancelledError, Exception):
            outcome = None
        if outcome is False:
            clear.add(aid)
        else:
            inspect.append(aid)
            if (isinstance(outcome, _w._MonitorLeaseReceipt) and outcome.pool is pool
                    and outcome.account_id == aid and outcome.worker_id == _w._WORKER_ID):
                unused[aid] = outcome
    released = await _w._release_confirmed_unused_monitor_leases(pool, unused)
    clear.update(released)
    inspect = [aid for aid in inspect if aid not in released]
    if inspect:
        try:
            # Lock visible rows before interpreting the lease; a busy row
            # may still be committing the original grant. Missing rows are
            # identified separately from rows skipped by SKIP LOCKED.
            async with pool.acquire(timeout=0.2) as conn:
                rows = await conn.fetch(
                    """WITH requested(id) AS (SELECT unnest($1::bigint[])),
                         locked AS MATERIALIZED (
                           SELECT a.id, COALESCE(a.op_lease_owner=$2
                                    AND a.op_lease_until>=statement_timestamp(),FALSE) AS own_live
                             FROM tg_accounts a JOIN requested r ON r.id=a.id
                            FOR UPDATE OF a SKIP LOCKED
                         )
                         SELECT r.id FROM requested r LEFT JOIN locked l ON l.id=r.id
                          WHERE l.own_live IS FALSE
                             OR NOT EXISTS (SELECT 1 FROM tg_accounts a WHERE a.id=r.id)""",
                    inspect, _w._WORKER_ID, timeout=0.2,
                )
            clear.update(int(row["id"]) for row in rows)
        except Exception as exc:
            _w.log.debug("Abandoned daily reservation still unconfirmed (%s)", type(exc).__name__)
    async with _w._accounts_lock:
        for aid in clear:
            if _w._daily_provisional_leases.get(aid) is resolved.get(aid) and aid in resolved:
                _w._daily_provisional_leases.pop(aid)
                _w._accounts_in_use.discard(aid)


async def renew_leases() -> int:
    """Heartbeat: продлить аренду аккаунтов, которые процесс РЕАЛЬНО держит.

    Вызывается из цикла воркера. Пока процесс жив — его аккаунты не уводят;
    умер — аренды истекают, и флот возвращается в оборот сам.

    КРИТИЧНО: продлеваем ТОЛЬКО те, что сейчас в памяти (`_accounts_in_use`), а НЕ
    все `in_operation=TRUE` с нашим op_lease_owner. Иначе ЗАЛИПШИЙ флаг (операция
    упала/не сняла in_operation, но в памяти держателя уже нет) продлевался бы
    ВЕЧНО — аренда никогда не истекает, и аккаунт навсегда «занят операцией»:
    прогрев стоит (день 0/14), фабрика/операции получают «все аккаунты заняты».
    Флаг без живого держателя в памяти теперь НЕ продлеваем — аренда истекает за
    TTL, и _db_claim/warmup/reconcile забирают аккаунт обратно.

    РАСХОЖДЕНИЕ ЛЕЧИМ, А НЕ ТОЛЬКО ЗАПИСЫВАЕМ. Обратный случай — аккаунт в
    памяти есть, а аренды в БД уже нет (кто-то снял `in_operation`, перебил
    `op_lease_owner`, или наше продление не доходило до базы дольше TTL и
    владелец разморозил флот кнопкой) — раньше заканчивался одной строкой в
    логе. Между этой строкой и катастрофой нет ничего: сессия продолжает
    работать без аренды, и через TTL аккаунт ЗАКОННО забирает другой
    исполнитель — это AUTH_KEY_DUPLICATED, самая дорогая поломка продукта.
    Поэтому на расхождении аренда берётся заново тем же арбитром (`_db_claim`,
    fail-closed): живую аренду соседа он не отбирает, а свободную строку
    возвращает нам, и защита восстанавливается в том же такте heartbeat.
    Не вернулось — вот это и есть настоящий конфликт: его и записываем.

    Возвращает число аккаунтов, аренда которых после такта подтверждённо наша.
    """
    if not _w._db_pool:
        return 0
    async with _w._daily_lease_snapshot_gate:
        await _w._reap_daily_provisionals(_w._db_pool)
        async with _w._accounts_lock:
            held = [int(a) for a in _w._accounts_in_use if a not in _w._daily_provisional_leases]
        if not held:
            return 0
        try:
            rows = await _w._db_pool.fetch(
                """UPDATE tg_accounts
                      SET op_lease_until = now() + make_interval(secs => $2)
                    WHERE op_lease_owner = $1 AND in_operation = TRUE
                      AND id = ANY($3::int[])
                 RETURNING id""",
                _w._WORKER_ID, float(_w._LEASE_TTL_S), held,
            )
            # RETURNING, а не счётчик строк: чтобы лечить расхождение, нужно знать
            # КАКИЕ аккаунты из него выпали, а не сколько их.
            ours = {int(r["id"]) for r in rows}
            drifted = [a for a in held if a not in ours]
            if not drifted:
                return len(ours)

            regained = set(await _w._db_claim(drifted))
            if regained:
                _w.log.warning(
                    "op_worker: аренда %d занятых аккаунтов пропала из БД и взята "
                    "заново (сессии работают, второго держателя нет)", len(regained),
                )
                _w._reliability_metric(
                    "infragram_account_lease_regained_total", len(regained))
            lost = [a for a in drifted if a not in regained]
            if lost:
                _w.log.error(
                    "op_worker: аренда %d из %d занятых аккаунтов не наша и взять "
                    "заново её не удалось — её держит кто-то другой, а операции "
                    "этими сессиями ещё идут", len(lost), len(held),
                )
                _w._reliability_metric(
                    "infragram_account_lease_renew_drift_total", len(lost))
            return len(ours) + len(regained)
        except Exception as e:
            _w.log.warning("op_worker: продление аренды не удалось: %s", e)
            return 0


async def _confirm_waited_account_lease(
    pool, op_id, ids, *, joining=(), health_deadline=None, health_generation=None, expected_generation=None,
):
    """Revalidate owner intent before the already-waiting attempt reserves a session."""
    attempt = _w._current_dispatch_attempt.get()
    if (op_id is None or (attempt is not None and attempt[0] != op_id)
            or (expected_generation is not None and expected_generation is not _w._db_pool_generation)):
        return None
    condition = ""
    args = (op_id,)
    if attempt is not None:
        condition = " AND owner_id=$2 AND claimed_by=$3 AND started_at=$4"
        args = attempt
    if health_deadline is not None:
        if (attempt is None or pool is not _w._db_pool or health_generation is not _w._db_pool_generation
                or time.monotonic() >= health_deadline):
            return None
        condition += " AND op_type='check_accounts_health'"
    async with pool.acquire() as conn, conn.transaction():
        # Owner writes serialize on this row. Keep the lock through the lease
        # transaction, but never do Telegram work while the row is locked.
        quick_columns = ", params AS quick_params" if health_deadline is not None else ""
        row = await conn.fetchrow(
            "SELECT params->'stopped_account_ids' AS stopped" + quick_columns + " FROM operation_queue "
            "WHERE id=$1 AND status='running' " + condition
            + " AND pause_requested IS NOT TRUE AND requires_approval IS NOT TRUE"
            " AND (scheduled_for IS NULL OR scheduled_for <= now())"
            " AND COALESCE(params->>'restart_pass','false')='false' FOR SHARE",
            *args,
        )
        if row is None:
            return None
        stopped = set(_w._as_id_list(row["stopped"]))
        # Stop-all writes the IDs before the separate whole-operation cancel.
        # A deferred share join has no DB account UPDATE, but is still admission.
        if stopped.intersection(ids) or stopped.intersection(joining):
            return None
        if health_deadline is not None:
            from services.operation_bus import is_ordinary_quick_owner_health
            params = row["quick_params"]
            if isinstance(params, str):
                try:
                    params = json.loads(params)
                except (TypeError, ValueError):
                    return None
            if (not isinstance(params, dict) or not is_ordinary_quick_owner_health(params)
                    or not set(ids).issubset(params["account_ids"])):
                return None
            # Only a fully cleared row qualifies for this optional handoff.
            # The ordinary claim can renew an old same-worker lease; this
            # path must not do so after a different or unconfirmed release.
            rows = await conn.fetch(
                "SELECT id FROM tg_accounts WHERE id=ANY($1::int[]) AND owner_id=$2 "
                "AND in_operation IS FALSE AND op_lease_owner IS NULL "
                "AND op_lease_until IS NULL ORDER BY id FOR NO KEY UPDATE",
                ids, attempt[1],
            )
            ids = [row["id"] for row in rows]
            if (pool is not _w._db_pool or health_generation is not _w._db_pool_generation
                    or time.monotonic() >= health_deadline):
                return None
        if expected_generation is not None and expected_generation is not _w._db_pool_generation:
            return None
        granted = await _w._db_claim(ids, confirmation_pool=conn)
        if expected_generation is not None and expected_generation is not _w._db_pool_generation:
            # The transaction still owns the update; roll it back rather than
            # making an old attempt's reservation visible after a rebind.
            raise RuntimeError("Lease pool changed during admission")
        return granted


async def _claim_with_provisional(
    pool, ids: list[int], *, op_id: int | None = None, cap: int | None = None,
    shared: bool = False, after_background_wait: bool = False, health_deadline: float | None = None,
    health_generation=None, expected_generation=None,
) -> list[int]:
    """Confirm the existing DB reservation before a local marker can be renewed.

    An abandoned reservation is never opened or renewed. If its transaction
    might have committed, the existing reaper waits for a DB observation and
    never shortens, forcibly releases, or transfers a current reservation.
    """
    ids = list(dict.fromkeys(ids))

    def confirmed_locked(granted, joinable):
        # Joins must still be eligible after waiting for database admission.
        joined = {a for a in joinable if _w._shareable_locked(a, op_id)}
        confirmed = granted | joined
        if op_id is not None and confirmed:
            _w._operation_account_locks.setdefault(op_id, set()).update(confirmed)
        if shared:
            for aid in granted:
                _w._op_shares[aid] = 1
            for aid in joined:
                _w._op_shares[aid] += 1
        if joined:
            _w._reliability_metric("infragram_op_shared_account_joins_total", len(joined))
        return [a for a in ids if a in confirmed]

    # Maintenance and capacity are not evidence of an occupied account.
    # Nothing belongs to this attempt while it waits, so cancellation is safe.
    # The background handoff and the local admission queue both yield
    # control. Reuse the same durable dispatch fence for either kind of wait.
    waited = after_background_wait
    fence_op_id = op_id if op_id is not None else _w._current_op.get()
    def stale_pool():
        return (pool is not _w._db_pool or
                (expected_generation is not None and expected_generation is not _w._db_pool_generation))
    while True:
        async with _w._daily_lease_snapshot_gate:
            async with _w._accounts_lock:
                if (stale_pool() or _w._shutting_down
                        or (health_deadline is not None and (health_generation is not _w._db_pool_generation
                                                             or time.monotonic() >= health_deadline))):
                    return []
                local = [a for a in ids
                         if a not in _w._accounts_in_use and a not in _w._daily_releases_in_flight
                         and (health_deadline is None or (
                             a not in _w._daily_uncertain_releases and not _w._daily_uncertain_release_overflow
                         ))]
                if cap is not None:
                    local = local[:max(0, cap)]
                joinable = [a for a in ids
                            if shared and health_deadline is None and _w._shareable_locked(a, op_id)]
                if not local and not (waited and joinable):
                    return confirmed_locked(set(), joinable)
                pending = len(_w._daily_provisional_leases)
                # An existing operation keeps its full requested batch. A
                # batch bigger than the local budget runs alone in this
                # admission phase; it does not change execution concurrency.
                budget = _w._MAX_EXCLUSIVE_PROVISIONALS
                if op_id is not None:
                    budget = max(budget, len(local))
                if pending + len(local) <= budget:
                    request = (
                        _w._confirm_waited_account_lease(
                            pool, fence_op_id, local, joining=joinable,
                            **({"expected_generation": expected_generation} if expected_generation is not None else {}),
                            **({"health_deadline": health_deadline, "health_generation": health_generation}
                               if health_deadline is not None else {}),
                        ) if waited else _w._db_claim(local, confirmation_pool=pool)
                    )
                    ticket = _w._DailyProvisionalLease(
                        asyncio.create_task(request), exclusive_pool=pool,
                    )
                    _w._accounts_in_use.update(local)
                    _w._daily_provisional_leases.update(dict.fromkeys(local, ticket))
                    break
                if op_id is None:
                    return []
        # Do not hold either lock while a different claim settles or the
        # existing reaper checks an abandoned claim.
        waited = True
        await asyncio.sleep(_w._PROVISIONAL_CAPACITY_POLL_S)
    try:
        outcome = await asyncio.shield(ticket.task)
        granted = set(outcome or ())
        async with _w._accounts_lock:
            if (ticket.abandoned or stale_pool() or _w._shutting_down
                    or (health_deadline is not None and (health_generation is not _w._db_pool_generation
                                                             or time.monotonic() >= health_deadline))):
                ticket.abandoned = True
                return []
            if any(_w._daily_provisional_leases.get(a) is not ticket for a in local):
                ticket.abandoned = True
                return []
            for aid in local:
                _w._daily_provisional_leases.pop(aid)
                if aid not in granted:
                    _w._accounts_in_use.discard(aid)
            if outcome is None:
                return []
            return confirmed_locked(granted.intersection(local), joinable)
    except asyncio.CancelledError:
        ticket.abandoned = True
        raise
    except Exception as exc:
        ticket.abandoned = True
        _w.log.warning("Exclusive reservation not confirmed (%s)", type(exc).__name__)
        return []


async def claim_background_held(acc_ids: list[int], wait_s: float | None = None) -> list[int]:
    """Дождаться и захватить аккаунты, которые держат ФОНОВЫЕ циклы процесса.

    Только для операции (спрос пишется на её имя). Ждём, пока среди
    `acc_ids` есть удерживаемые фоном и не вышел срок; аккаунты, которые
    держит другая операция или реплика, не ждём — их удержание длинное.
    Возвращает захваченные за время ожидания.
    """
    pending = [int(a) for a in acc_ids]
    got: list[int] = []
    if not pending or _w._current_op.get() is None:
        return got
    deadline = time.monotonic() + (_w._BG_HOLD_WAIT_S if wait_s is None else float(wait_s))
    # Observe the release receipt only on a single-account request. A batch
    # keeps its existing policy and must not hold a new partial lease while
    # waiting for a different release the caller has not seen.
    direct_id = pending[0] if len(pending) == 1 else None
    receipt = None
    generation = _w._db_pool_generation
    while pending:
        if time.monotonic() >= deadline:
            break
        async with _w._accounts_lock:
            if receipt is None and direct_id is not None:
                receipt = _w._background_release_receipts.get(direct_id)
            waiting = [a for a in pending if _w._held_by_background_locked(a)]
        if receipt is not None:
            if _w._db_pool_generation is not generation or _w._shutting_down:
                break
            if not receipt.done():
                await asyncio.sleep(_w._BG_HOLD_POLL_S)
                continue
            if receipt.result():
                got = await _w._try_claim_accounts_now(
                    pending, after_background_wait=True, expected_generation=generation,
                )
                _w._drop_op_demand(got)
            break
        if waiting:
            _w._note_op_demand(waiting)
            await asyncio.sleep(_w._BG_HOLD_POLL_S)
            more = await _w._try_claim_accounts_now(waiting, after_background_wait=True)
        else:
            # A local background holder may have completed before this poll.
            more = await _w._try_claim_accounts_now(pending, after_background_wait=True)
        if more:
            _w._drop_op_demand(more)
            got.extend(more)
            pending = [a for a in pending if a not in set(more)]
        elif not waiting:
            # Ничем фон не держит и забрать не вышло — это уже чужая аренда.
            break
    if got:
        _w.log.info("op=%s: дождался %d аккаунтов, которые уступил фоновый прогрев",
                 _w._current_op.get(), len(got))
    return got


async def _claim_shared(
    op_id: int, ids: list[int], *, after_background_wait: bool = False, expected_generation=None,
) -> list[int]:
    """Захват под операцию в режиме совместной работы (см. _op_shares).

    Свободный аккаунт берётся как раньше (локально + аренда в БД) и становится
    «операционным» с одной долей. Аккаунт, который уже держат ДРУГИЕ операции
    этого процесса, получает ещё одну долю без похода в БД: аренда уже наша и
    продлевается heartbeat'ом. Аккаунт фонового цикла и свой же аккаунт
    повторно не берутся — ровно как без флага.
    """
    if _w._db_pool is not None:
        return await _w._claim_with_provisional(
            _w._db_pool, ids, op_id=op_id, shared=True,
            after_background_wait=after_background_wait,
            **({"expected_generation": expected_generation} if expected_generation is not None else {}),
        )
    fresh: list[int] = []
    joined: list[int] = []
    async with _w._accounts_lock:
        for aid in ids:
            if aid not in _w._accounts_in_use:
                fresh.append(aid)
                _w._accounts_in_use.add(aid)
            elif _w._shareable_locked(aid, op_id):
                _w._op_shares[aid] = _w._op_shares.get(aid, 0) + 1
                joined.append(aid)
        held = _w._operation_account_locks.setdefault(op_id, set())
        held.update(fresh)
        held.update(joined)
        for aid in fresh:
            _w._op_shares[aid] = 1
    granted = set(await _w._db_claim(fresh)) if fresh else set()
    lost = [a for a in fresh if a not in granted]
    if lost:
        async with _w._accounts_lock:
            held = _w._operation_account_locks.get(op_id, set())
            for aid in lost:
                if aid not in _w._daily_provisional_leases:
                    _w._accounts_in_use.discard(aid)
                _w._op_shares.pop(aid, None)
                held.discard(aid)
            if not held:
                _w._operation_account_locks.pop(op_id, None)
    if joined:
        _w._reliability_metric("infragram_op_shared_account_joins_total", len(joined))
    return [a for a in ids if a in granted or a in joined]


async def _wait_quick_health_release(pool, op_id, ids, *, shared, cap):
    """Wait for a witnessed local background release, never a foreign lease."""
    deadline = time.monotonic() + _w._BG_HOLD_WAIT_S
    if time.monotonic() >= deadline:
        return []
    watched = {}
    loop = asyncio.get_running_loop()
    async with _w._accounts_lock:
        if _w._db_pool is not pool or _w._shutting_down:
            return []
        generation = _w._db_pool_generation
        for aid in dict.fromkeys(ids):
            if aid not in _w._daily_provisional_leases and _w._held_by_background_locked(aid):
                watched[aid] = loop.create_future()
                _w._quick_health_release_waiters.setdefault(aid, set()).add(watched[aid])
    if not watched:
        return []
    got = []
    try:
        _w._note_op_demand(watched)
        while watched and (cap is None or len(got) < cap):
            remaining = deadline - time.monotonic()
            if remaining <= 0 or _w._db_pool is not pool or generation is not _w._db_pool_generation or _w._shutting_down:
                break
            ready, _ = await asyncio.wait(watched.values(), timeout=remaining,
                                          return_when=asyncio.FIRST_COMPLETED)
            if not ready:
                break
            finished = [aid for aid, future in watched.items() if future in ready]
            accepted = [aid for aid in finished if watched.pop(aid).result() is True]
            if not accepted:
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0 or _w._db_pool is not pool or generation is not _w._db_pool_generation or _w._shutting_down:
                break
            try:
                more = await asyncio.wait_for(_w._claim_with_provisional(
                    pool, accepted, op_id=op_id, cap=None if cap is None else cap - len(got),
                    shared=shared, after_background_wait=True, health_deadline=deadline,
                    health_generation=generation,
                ), timeout=remaining)
            except asyncio.TimeoutError:
                break
            got.extend(more)
            _w._drop_op_demand(more)
        return got
    finally:
        # Same event loop, no await; unregister only this caller's futures.
        for aid, future in watched.items():
            attached = _w._quick_health_release_waiters.get(aid)
            if attached is not None:
                attached.discard(future)
                if not attached:
                    _w._quick_health_release_waiters.pop(aid, None)


async def _rebalance_claim(op_id: int, owner_id: int, held: list) -> list:
    """Честный дележ НА ЛЕТУ: отдать часть уже захваченных аккаунтов, если
    после старта операции появились другие ПАРАЛЛЕЛЬНЫЕ (running) операции
    того же владельца.

    _claim_available_accounts считает справедливую долю только в МОМЕНТ
    первого захвата. Долгая операция, стартовавшая в одиночку, забирает весь
    свободный флот и держит его до самого конца — вторая операция того же
    владельца ждёт полного завершения первой вместо совместного прогресса
    (жалоба владельца: «нужно, чтобы шли постепенно-параллельно, не падая
    из-за занятого флота»). Здесь та же формула доли, пересчитанная посреди
    прогона: если доля уменьшилась — лишнее возвращается в пул тем же путём,
    что и обычное освобождение (release_accounts), и почти сразу подхватывается
    той операцией, что ждёт (напрямую или через живую очередь _requeue_op_no_accounts).

    Не претендует на то, чтобы быть справедливым В КАЖДЫЙ момент — только
    сходится к честной доле со временем, не блокируя прогресс ни одной из
    операций и не открывая двух сессий на одном аккаунте одновременно.

    ГДЕ ЭТО УМЕСТНО — и где НЕТ. Отдать аккаунт можно там, где работа ДЕЛИТСЯ
    между аккаунтами: массовый инвайт (цели разбиты по аккаунтам) и рассылка
    ЛС (получатели разбиты так же). Там уход аккаунта означает только то, что
    операция пойдёт медленнее, а работа всё равно будет сделана.

    Нельзя там, где работа РАЗМНОЖЕНА по аккаунтам или привязана к конкретному
    аккаунту:
      * массовое вступление и выход — единица работы это пара (аккаунт,
        ссылка), каждый аккаунт вступает в ВЕСЬ список. Отданный аккаунт свои
        вступления не сделает никогда, и владелец получит меньше, чем просил,
        а не позже;
      * публикация по своим каналам (`_exec_mass_publish`,
        `_exec_bulk_post_chans`) — канал умеет публиковать только тот аккаунт,
        который им админит. Отдать его значит оставить его каналы без поста
        вообще.
    Для таких типов честный дележ — это НЕ отдавать флот посреди прогона, а
    просить меньше на входе (доля считается при захвате)."""
    if not held or not owner_id or not _w._db_pool:
        return held
    if _w.shared_ops_mode(owner_id):
        # Операции делят аккаунты, а не флот: отдавать нечего.
        return held
    try:
        async with _w._active_lock:
            other_ids = [int(i) for i in _w._active_op_ids if int(i) != op_id]
        n_run = 0
        if other_ids:
            n_run = int(await _w._db_pool.fetchval(
                "SELECT COUNT(*) FROM operation_queue "
                "WHERE owner_id=$1 AND status='running' AND id = ANY($2::bigint[])",
                owner_id, other_ids,
            ) or 0)
        # Операции того же владельца, ПАРКОВАННЫЕ в ожидании свободного флота:
        # _requeue_op_no_accounts вернул их в status='pending' с отметкой
        # acct_wait_since, поэтому в _active_op_ids этого процесса их уже нет и
        # прежний счётчик (только 'running' среди other_ids) их НЕ видел. Из-за
        # этого операция, захватившая весь свободный флот, НИКОГДА не уступала
        # ждущему — тот крутился в «живой очереди» до предела _ACCT_WAIT_MAX_MIN
        # и падал «все аккаунты заняты» (жалоба: операция #251 «не запустилась:
        # все аккаунты 20 мин были заняты»). Теперь ждущие учитываются как
        # реальный конкурентный спрос, и держащий отдаёт им справедливую долю —
        # на следующем повторе ожидающая операция её забирает и стартует.
        n_wait = int(await _w._db_pool.fetchval(
            "SELECT COUNT(*) FROM operation_queue "
            "WHERE owner_id=$1 AND status='pending' AND acct_wait_since IS NOT NULL",
            owner_id,
        ) or 0)
        if not n_run and not n_wait:
            return held
        concurrency = 1 + max(0, n_run) + max(0, n_wait)
    except Exception:
        return held
    if concurrency <= 1:
        return held
    fair_share = max(_w._MIN_ACCOUNTS_PER_OP, -(-len(held) // concurrency))
    if len(held) <= fair_share:
        return held
    keep, give_back = held[:fair_share], held[fair_share:]
    await _w.release_accounts([int(a["id"]) for a in give_back])
    _w.log.info(
        "op=%d: отдал %d/%d аккаунтов в общий пул — конкурентный спрос владельца "
        "стал %d (идут %d + ждут флот %d, справедливая доля %d)",
        op_id, len(give_back), len(held), concurrency, n_run, n_wait, fair_share,
    )
    return keep


async def _claim_single_account(
    pool: asyncpg.Pool, owner_id: int, params: dict, *, op_class: str | None = None,
) -> "tuple[dict | None, dict | None]":
    """Достать аккаунт одиночной операции и АТОМАРНО захватить его под сессию.

    Возвращает (acc, None) при успехе либо (None, готовый результат-отказ) —
    вызывающий сразу возвращает второй элемент. Освобождать обязан сам:
    `await release_accounts([int(acc["id"])])` в finally.

    Один пролог на все одиночные исполнители (выход из чатов, чтение диалогов,
    удаление переписки/контактов): раньше он был скопирован в каждый, и во всех
    копиях НЕ ХВАТАЛО захвата — операция открывала живую сессию на аккаунте,
    который в этот момент мог вести массовую операцию или прогрев. Две сессии на
    одном auth-key → AUTH_KEY_DUPLICATED.
    """
    account_id = params.get("account_id")
    if not account_id:
        return None, {"status": "failed", "summary": "⚠️ account_id не указан"}
    try:
        acc = await pool.fetchrow(
            "SELECT *, (SELECT proxy_url FROM user_proxies up "
            "WHERE up.id=tg_accounts.proxy_id AND up.is_active=TRUE) AS proxy_url "
            "FROM tg_accounts WHERE id=$1 AND owner_id=$2 "
            "AND is_active=TRUE AND session_str IS NOT NULL",
            int(account_id), owner_id,
        )
    except Exception as exc:
        return None, {"status": "failed", "summary": f"⚠️ Ошибка получения аккаунта: {exc}"}
    if not acc:
        return None, {"status": "failed",
                      "summary": "⚠️ Аккаунт не найден, отключён или нет сессии"}
    # Пауза Telegram и мёртвый статус — до захвата: нет смысла занимать аккаунт,
    # которым всё равно нельзя работать. Эти операции делают десятки записывающих
    # вызовов (выход из чатов, чистка ЛС и контактов), то есть внутрь окна паузы
    # уходил бы не один запрос, а серия.
    _parked = await _w._single_account_parked(
        pool, int(acc["id"]), summary_key=True, op_class=op_class)
    if _parked:
        return None, _parked
    if not await _w.try_claim_account(int(acc["id"])):
        return None, {"status": "requeue",
                      "summary": "⏳ Аккаунт занят другой операцией — попробуйте позже"}
    return dict(acc), None


# Импорт ядра в конце модуля: op_worker сам импортирует этот модуль в конце своего,
# так что порядок импорта любой.
from services import op_worker as _w  # noqa: E402
