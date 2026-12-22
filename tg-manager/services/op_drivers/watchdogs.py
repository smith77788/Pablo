"""Сторожа очереди операций: зависшие и брошенные операции, разрыв цепочки повторов, сводка тревог владельцу, срок канала тревог.

Перенесено из services/op_worker.py без изменений логики (R7). Общие помощники
ядра берутся как _w.<имя> во время вызова, поэтому подмены в тестах
(monkeypatch op_worker.X) действуют как раньше.
"""
from __future__ import annotations

import asyncpg
from dataclasses import dataclass
import json
import time


async def _watchdog_stale(pool: asyncpg.Pool, bot=None) -> None:
    """Периодически сбрасывает 'running' операции, которые висят дольше N минут.

    Исключает операции, которые реально выполняются в памяти (_active_op_ids),
    чтобы не перезапустить strike/bulk-op пока первый прогон ещё идёт.

    При горизонтальном исполнителе — чьи операции чинить (`_repair_scope_sql`):
    лидер — свои, бесхозные и умерших процессов. Два особых прохода ставят
    режим через `_stale_mode` (сигнатура общая, её держат сторожа набора):
    `_watchdog_stale_mine` — только свои, `_sweep_dead_executor_ops` —
    операции умерших процессов без ожидания 60 минут.
    """
    scope, min_age_min, source = _w._stale_mode.get() or (
        ("leader" if _w.sharded_mode() else None), None, "watchdog")
    _age = _w._STALE_RUNNING_TIMEOUT_MIN if min_age_min is None else int(min_age_min)
    _scope_args: tuple = ()
    if scope is not None:
        _scope_args = (_w._WORKER_ID, float(_w._EXECUTOR_DEAD_S))
    try:
        async with _w._active_lock:
            active_now: frozenset[int] = frozenset(_w._active_op_ids)

        active_ids_list = list(active_now) if active_now else None

        await _w._park_stale_health_owner_intent(
            pool,
            "started_at < now() - make_interval(mins => $1)"
            + " AND ($2::bigint[] IS NULL OR id != ALL($2::bigint[])) AND "
            + _w._repair_scope_sql(scope, "$3", "$4"),
            _age, active_ids_list, *_scope_args,
        )

        # Исчерпавшие бюджет живучести — в failed, а не на очередной круг.
        # Без этого операция, которая ВЕШАЕТ исполнителя (а не роняет его),
        # раз в 60 минут бесконечно забирала слот и аккаунты флота: сторож
        # исправно возвращал её в pending, воркер исправно подхватывал, и так
        # до ручного вмешательства владельца.
        # RETURNING — по той же причине, что и в _reset_stale_running:
        # дозакрыть операцию (результат, подпись, слово владельцу) можно только
        # по строкам, а гасить её обязан один атомарный UPDATE.
        poisoned_rows = await pool.fetch(
            """UPDATE operation_queue
                SET status = 'failed', finished_at = now(), started_at = NULL,
                    -- причина — по исчерпанному пределу, как на старте
                    error_msg = COALESCE(error_msg,
                        CASE WHEN COALESCE(revive_count, 0) >= $3
                             THEN $4 ELSE $6 END)
                WHERE status = 'running'
                  AND started_at < now() - make_interval(mins => $1)
                  AND ($2::bigint[] IS NULL OR id != ALL($2::bigint[]))
                  AND """ + _w._repair_scope_sql(scope, "$7", "$8") + _w._SKIP_HEALTH_OWNER_INTENT + """
                  AND (COALESCE(revive_count, 0) >= $3
                       OR (COALESCE(revive_total, 0) >= $5
                           AND COALESCE(revive_mark, 0)
                               <= COALESCE(revive_total, 0)))
             RETURNING id, owner_id, op_type, params, done_items, total_items,
                       revive_count, revive_total""",
            _age,
            active_ids_list,
            _w._MAX_REVIVES,
            _w._POISON_ERROR.format(n=_w._times(_w._MAX_REVIVES)),
            _w._MAX_REVIVES_TOTAL,
            _w._POISON_ERROR_TOTAL.format(n=_w._times(_w._MAX_REVIVES_TOTAL)),
            *_scope_args,
        )
        poisoned_n = len(poisoned_rows)
        if poisoned_n:
            _w.log.error(
                "op_worker watchdog: %d hung ops exceeded revive budget (%d) → failed",
                poisoned_n, _w._MAX_REVIVES,
            )
            if source == "dead_executor":
                _w._reliability_metric("infragram_op_poisoned_total", poisoned_n, source="dead_executor")
            else:
                _w._reliability_metric("infragram_op_poisoned_total", poisoned_n, source="watchdog")
            for _poisoned in poisoned_rows:
                # В своей защите — по той же причине, что на старте: ниже
                # стоит общий возврат зависших операций в очередь, и одно
                # исключение здесь отменяло его на каждом круге.
                await _w._maintenance_step(
                    f"finish_poisoned_op:{(_poisoned or {}).get('id')}",
                    lambda r=_poisoned: _w._finish_poisoned_op(
                        pool, r, source=source, bot=bot))

        result = await pool.execute(
            # done_items=0 при пере-подхвате зависшей op — исполнитель прогоняет с
            # нуля, счётчик не должен копиться поверх прошлого (класс «done>total»).
            """UPDATE operation_queue
                SET status = 'pending', started_at = NULL,
                    -- та же причина, что в _reset_stale_running
                    acct_wait_since = NULL,
                    -- продвинулась — счётчик подряд идущих обнулён
                    revive_count = CASE
                        WHEN COALESCE(done_items, 0) > COALESCE(revive_mark, 0)
                        THEN 0 ELSE COALESCE(revive_count, 0) + 1 END,
                    revive_total = COALESCE(revive_total, 0) + 1,
                    revive_mark = GREATEST(COALESCE(revive_mark, 0),
                                           COALESCE(done_items, 0)),
                    done_items = 0,
                    last_error = $3
                WHERE status = 'running'
                  AND started_at < now() - make_interval(mins => $1)
                  AND ($2::bigint[] IS NULL OR id != ALL($2::bigint[]))
                  AND """ + _w._repair_scope_sql(scope, "$4", "$5") + _w._SKIP_HEALTH_OWNER_INTENT,
            _age,
            active_ids_list,
            (_w._REVIVE_AFTER_DEATH if source == "dead_executor"
             else _w._REVIVE_AFTER_SILENCE.format(mins=_w._STALE_RUNNING_TIMEOUT_MIN)),
            *_scope_args,
        )
        count = int((result or "UPDATE 0").split()[-1])
        if count:
            _w.log.warning("op_worker watchdog: reset %d stale running ops → pending", count)
            if source == "dead_executor":
                _w._reliability_metric("infragram_op_revives_total", count, source="dead_executor")
            else:
                _w._reliability_metric("infragram_op_revives_total", count, source="watchdog")
    except Exception as e:
        _w.log_exc_swallow(_w.log, f"op_worker watchdog error: {e}")


async def _sweep_dead_executor_ops(pool: asyncpg.Pool, bot=None) -> None:
    """Горизонтальный исполнитель: вернуть в очередь операции умерших процессов.

    Процесс-исполнитель умер (OOM, SIGKILL, потеря узла) — его операции
    остаются 'running' с его worker_id в `claimed_by`. Ждать для них 60 минут
    общего сторожа незачем: смерть видна по хартбиту за _EXECUTOR_DEAD_S, а
    аренды его аккаунтов истекают сами (`_LEASE_TTL_S`). Бюджет живучести
    списывается как за падение — так и есть.
    """
    tok = _w._stale_mode.set(("dead", 0, "dead_executor"))
    try:
        await _w._watchdog_stale(pool, bot)
    finally:
        _w._stale_mode.reset(tok)


async def _watchdog_stale_mine(pool: asyncpg.Pool, bot=None) -> None:
    """Сторож зависших исполнителя без лидерства: только свои операции."""
    tok = _w._stale_mode.set(("mine", None, "watchdog"))
    try:
        await _w._watchdog_stale(pool, bot)
    finally:
        _w._stale_mode.reset(tok)


@dataclass
class _CancelOrphanScan:
    after_id: int = 0


async def _watchdog_cancelled_orphans(
    pool: asyncpg.Pool, bot=None, *, scan: _w._CancelOrphanScan | None = None,
) -> int:
    """Дописать итог отменённым операциям, которых больше никто не закроет.

    ПОЧЕМУ ТАКИЕ ВООБЩЕ ЕСТЬ. Отмена ходит одной дверью (`operation_bus.cancel`),
    и дверь делит работу: ОЖИДАЮЩУЮ операцию закрывает сама, а ЗАПУЩЕННУЮ
    сознательно оставляет исполнителю — тот увидит 'cancelled' и позовёт
    `_finish_cancelled_op`. Допущение верное, но держится только пока процесс
    жив. Railway шлёт SIGTERM на каждом деплое, а исполнитель может в этот
    момент сидеть во флуд-паузе и до проверки отмены не дойти. Тогда операция
    остаётся терминальной и ПУСТОЙ: `result IS NULL`.

    Цена пустого итога — та же, что разбирает докстринг `_finish_cancelled_op`:
    владелец видит «Отменено» без единой цифры, хотя часть целей отработана, и
    именно по этой цифре решает, продолжать ли и с какого места; исхода нет на
    графике; в подписанном аудит-трейле операции нет; память организма не
    узнала об отмене. И починить это нечем: `_reset_stale_running` при старте и
    сторож зависших трогают только 'running', то есть ни рестарт, ни время
    такую операцию не чинят.

    КОГО НЕ ТРОГАЕМ. Активные в этом процессе (`_active_op_ids`) — тот же
    критерий, по которому их щадят оба сторожа зависших: их закроет сам
    исполнитель. Отменённые только что — см. `_CANCEL_ORPHAN_GRACE_MIN`. Уже
    имеющие `result` — иначе исход объявлялся бы заново на каждом круге.

    Закрываем единственной дверью закрытия отмены (`_finish_cancelled_op`):
    она пишет статус, результат, метрику, аудит и событие шины. Своего UPDATE
    здесь нет намеренно — ровно на самодельных закрытиях и терялась половина
    итога. Отдельного сообщения владельцу не посылаем: об отмене он уже знает,
    он её и нажал.

    Возвращает число закрытых операций. Никогда не бросает.
    """
    closed = 0
    scope = "leader" if _w.sharded_mode() else None
    try:
        async with _w._active_lock:
            active_now: frozenset[int] = frozenset(_w._active_op_ids)
        rows = await _w._safe_fetch(
            pool,
            """SELECT id, owner_id, op_type, params, started_at, finished_at, claimed_by
                 FROM operation_queue
                WHERE status = 'cancelled'
                  AND result IS NULL
                  AND finished_at < now() - make_interval(mins => $1::int)
                  AND ($2::bigint[] IS NULL OR id != ALL($2::bigint[]))
                  AND id > $4
                  -- горизонтальный исполнитель: отмену, которую сворачивает
                  -- живой сосед, закроет он сам
                  AND """ + _w._repair_scope_sql(scope, "$5", "$6") + """
                ORDER BY id
                LIMIT $3::int""",
            _w._CANCEL_ORPHAN_GRACE_MIN,
            (list(active_now) or None),
            _w._CANCEL_ORPHAN_BATCH,
            scan.after_id if scan is not None else 0,
            *((_w._WORKER_ID, float(_w._EXECUTOR_DEAD_S)) if scope is not None else ()),
            log_ctx="[watchdog_cancel_orphans]",
        )
        # Advance even past unavailable proof so one old damaged batch
        # cannot prevent later valid receipts from ever being examined.
        visited = 0
        deadline = time.monotonic() + _w._CANCEL_ORPHAN_PASS_S
        for row in rows:
            if scan is not None and visited and time.monotonic() >= deadline:
                break
            op_id = int(row["id"])
            visited += 1
            if scan is not None:
                scan.after_id = op_id
            try:
                raw_params = row["params"]
                params = raw_params
                if isinstance(params, str):
                    try:
                        params = json.loads(params)
                    except (ValueError, TypeError):
                        params = None
                if not isinstance(params, dict):
                    params = {}
                owner_id = int(row["owner_id"])
                family_evidence: list[dict] = []
                ok_n, failed_n = await _w._journal_counters(
                    pool, op_id, recovery_owner_id=owner_id, terminal_cancelled=True,
                    family_evidence=family_evidence,
                )
                # Длительность по отметкам очереди: своих счётчиков у брошенной
                # операции нет вовсе — её исполнителя уже нет в живых.
                started, finished = row["started_at"], row["finished_at"]
                duration_s = 0.0
                if started is not None and finished is not None:
                    try:
                        duration_s = max(
                            0.0, (finished - started).total_seconds())
                    except (TypeError, AttributeError):
                        duration_s = 0.0
                summary = (
                    f"🚫 Отменена на ходу, успело {ok_n}" if ok_n
                    else "🚫 Отменена на ходу. В журнале нет подтверждённых успехов")
                if await _w._finish_cancelled_op(
                    pool, op_id, owner_id,
                    str(row["op_type"] or "unknown"), params,
                    {"status": _w.op_status.CANCELLED, "ok": ok_n,
                     "failed": failed_n, "total": ok_n + failed_n,
                     "summary": summary},
                    duration_s, orphan_snapshot=(
                        finished, started, row["claimed_by"],
                        raw_params if isinstance(raw_params, str) or raw_params is None else json.dumps(raw_params),
                    ), family_evidence=family_evidence,
                ):
                    closed += 1
            except Exception:
                _w.log_exc_swallow(
                    _w.log, f"op_worker: итог брошенной отмены op={op_id}")
        if scan is not None and visited == len(rows) < _w._CANCEL_ORPHAN_BATCH:
            scan.after_id = 0
        if closed:
            _w.log.warning(
                "op_worker watchdog: дописан итог %d отменённым операциям, "
                "закрыть которые было некому (воркер умер между отменой и "
                "сворачиванием исполнителя)", closed)
            _w._reliability_metric(
                "infragram_op_cancel_orphans_closed_total", closed)
    except Exception as e:
        _w.log_exc_swallow(_w.log, f"op_worker cancel-orphan watchdog error: {e}")
    return closed


async def _watchdog_recurring_chain(pool: asyncpg.Pool, bot: _w.Bot) -> int:
    """Продолжить расписание, оборвавшееся на закрытии круга. Возвращает число.

    ПОЧЕМУ ОБРЫВ ВОЗМОЖЕН. Порядок на пути завершения такой: сперва
    терминальный статус круга, потом объявление исхода, и только потом
    продление (`_reschedule_recurring`). Порядок правильный — продление идёт
    через шину, то есть через предохранитель и гейт тарифа, и делать это до
    закрытия круга нельзя. Но между двумя записями есть зазор, а SIGTERM на
    Railway приходит когда угодно: круг закрыт, следующий не поставлен, и
    закрытую операцию больше никто не смотрит. Расписание умирало НАВСЕГДА, и
    владелец узнавал об этом по тишине в канале — тот же исход, про который
    докстринг `_reschedule_recurring` говорит «хуже всего, что владелец об
    этом не узнавал», только причина другая и не закрытая.

    КАК ОТЛИЧИТЬ ОБРЫВ ОТ ЗДОРОВОЙ ЦЕПОЧКИ. Продление ставит на закрытом круге
    отметку `recurring_next_op`. Нет отметки — продления не было. Этого мало:
    круги, закрытые ДО появления отметки, её тоже не имеют, а продолжены были.
    Поэтому второе условие: у владельца не должно остаться ни одного живого
    круга этой же цепочки (сверяем по метке, с которой расписание и живёт).
    Сомнение всегда трактуется в пользу «не трогать»: лишний круг автопостинга
    — это второй пост в канал, то есть именно то, чего избегаем.

    Продолжаем ЧЕРЕЗ `_reschedule_recurring`, а не своим INSERT: все защиты
    (allowlist типов, repeat_count, счётчик неудач подряд, предохранитель,
    тариф) остаются на месте. Если продление не состоялось и после этого
    (тип не из списка, повторы исчерпаны, предохранитель), ставим отметку 0 —
    иначе сторож брался бы за один и тот же круг каждые пять минут.
    """
    repaired = 0
    try:
        rows = await _w._safe_fetch(
            pool,
            f"""SELECT id, owner_id, op_type, params, status,
                      regexp_replace(COALESCE(label, ''), ' ↻$', '') AS base_label
                 FROM operation_queue
                WHERE status IN {_w.op_status.sql_terminal_list()}
                  AND status <> 'cancelled'
                  AND finished_at IS NOT NULL
                  AND finished_at < now() - make_interval(mins => $1::int)
                  AND finished_at > now() - make_interval(hours => $2::int)
                  AND COALESCE((params->>'repeat_interval_min')::int, 0) > 0
                  AND params->>'recurring_next_op' IS NULL
                  AND result->>'recurring_stop_reason' IS NULL
                ORDER BY finished_at
                LIMIT $3::int""",
            _w._RECURRING_REPAIR_MIN_AGE_MIN,
            _w._RECURRING_REPAIR_MAX_AGE_H,
            _w._RECURRING_REPAIR_BATCH,
            log_ctx="[watchdog_recurring_chain]",
        )
        for row in rows:
            op_id = int(row["id"])
            params = row["params"]
            if isinstance(params, str):
                try:
                    params = json.loads(params)
                except (ValueError, TypeError):
                    params = None
            if not isinstance(params, dict):
                continue
            # Живой круг этой же цепочки = расписание не оборвано. И ЛЮБОЙ
            # БОЛЕЕ ПОЗДНИЙ круг — тоже, в каком бы статусе он ни был: значит
            # продление было, а отметка на этом круге просто не записалась
            # (её пишет `_safe_execute`, который на сбое молчит). Раньше
            # проверялись только живые, и цепочка, чей следующий круг
            # владелец ОТМЕНИЛ, выглядела «оборванной на закрытии» — сторож
            # заводил новый круг, и отменённый автопостинг возвращался сам.
            # Сомнение — в пользу «не трогать» (см. докстринг).
            # Прямой запрос, а не _safe_fetchval: тот отдаёт None и на «нет
            # строк», и на сбой базы, а здесь сбой обязан значить «не трогать»
            # — цена ошибки второй пост в канал.
            try:
                alive = await pool.fetchval(
                    f"""SELECT 1 FROM operation_queue
                         WHERE owner_id = $1 AND op_type = $2
                           AND (status NOT IN {_w.op_status.sql_terminal_list()}
                                OR id > $4)
                           AND regexp_replace(COALESCE(label, ''), ' ↻$', '') = $3
                         LIMIT 1""",
                    int(row["owner_id"]), str(row["op_type"]),
                    row["base_label"], op_id)
            except Exception as _ae:
                _w.log_exc_swallow(_w.log, f"recurring_chain_alive op={op_id}: {_ae}")
                continue
            if alive:
                continue
            _w.log.warning(
                "op_worker: расписание op=%d оборвалось на закрытии круга "
                "(следующий круг не поставлен) — продолжаю", op_id)
            await _w._reschedule_recurring(
                pool, bot, op_id, int(row["owner_id"]), str(row["op_type"]),
                params,
                productive=_w.op_status.is_productive(str(row["status"])),
                why="перерыв в работе воркера на закрытии круга",
            )
            placed = await _w._safe_fetchval(
                pool,
                "SELECT params->>'recurring_next_op' FROM operation_queue WHERE id=$1",
                op_id, log_ctx=f"[recurring_chain_check op={op_id}]")
            if placed:
                repaired += 1
            else:
                # Продления не будет (тип, повторы, предохранитель, тариф) —
                # помечаем, чтобы не возвращаться к этому кругу каждые 5 минут.
                await _w._safe_execute(
                    pool,
                    "UPDATE operation_queue "
                    "   SET params = jsonb_set(COALESCE(params, '{}'::jsonb), "
                    "                          '{recurring_next_op}', to_jsonb(0)) "
                    " WHERE id = $1",
                    op_id, log_ctx=f"[recurring_chain_giveup op={op_id}]")
        if repaired:
            _w._reliability_metric("infragram_recurring_chains_repaired_total", repaired)
    except Exception as e:
        _w.log_exc_swallow(_w.log, f"op_worker recurring-chain watchdog error: {e}")
    return repaired


async def _reconcile_in_operation(pool: asyncpg.Pool) -> None:
    """Снять залипший in_operation=TRUE с аккаунтов, которые НЕ держит ни одна
    живая операция (in-memory _accounts_in_use — источник истины).

    Зачем: множество подсистем (warmup, ghost, health, proxy-rotation, monitor)
    фильтруют `in_operation=FALSE`. Если операция умерла/была сброшена сторожем,
    её DB-флаг мог остаться TRUE — аккаунт становится «зомби»: молча выпадает из
    прогрева/призрака/ротации до полного рестарта. Реконсилер лечит это без
    рестарта: чистит флаг там, где память говорит «свободен».

    ПАМЯТЬ ЭТОГО ПРОЦЕССА — НЕ ПОЛНАЯ КАРТИНА. Раньше здесь стоял ровно такой
    вывод, и запрос снимал флаг со всего, чего нет в `_accounts_in_use`. Пока
    процесс один, это верно; со второй репликой (роль web + worker штатно
    разносится) реконсилер видит своё множество и отбирает сессии, которые
    прямо сейчас держит сосед — то есть ведёт ровно к AUTH_KEY_DUPLICATED, от
    которого аренда и защищает. `_db_release` это давно учитывает, реконсилер —
    нет, хотя пишет в ту же колонку.

    Поэтому чистим только то, за что никто живой не отвечает: свою аренду
    (наш зомби-флаг), истёкшую и отсутствующую (legacy-строки до миграции
    аренды). Чужую живую аренду не трогаем — тот же предикат, что на старте в
    reset_stale_in_operation.
    """
    try:
        async with _w._daily_lease_snapshot_gate:
            async with _w._accounts_lock:
                held = [int(a) for a in _w._accounts_in_use]
            result = await pool.execute(
                "UPDATE tg_accounts SET in_operation=FALSE, "
                "       op_lease_until=NULL, op_lease_owner=NULL "
                "WHERE COALESCE(in_operation, FALSE)=TRUE "
                "  AND ($1::int[] IS NULL OR id <> ALL($1::int[])) "
                "  AND (op_lease_owner = $2 OR op_lease_owner IS NULL "
                "       OR op_lease_until IS NULL OR op_lease_until < now())",
                held or None, _w._WORKER_ID,
            )
        freed = int((result or "UPDATE 0").split()[-1])
        if freed:
            _w.log.warning(
                "op_worker reconcile: freed %d zombie in_operation flags "
                "(no live op held them)", freed)
    except Exception as e:
        _w.log_exc_swallow(_w.log, f"op_worker reconcile error: {e}")


async def _watchdog_alerts(pool: asyncpg.Pool, bot: _w.Bot) -> None:
    """Детектирует застрявшие операции и шлёт разовый алерт админам.

    - pending > _STUCK_PENDING_MIN: очередь не разбирается (перегруз/неизвестный op_type)
    - running > _LONG_RUNNING_MIN: вероятно завис (приближается к авто-reset)
    - откладываемая > _POSTPONED_TOO_LONG_H: срок переносят, работа не идёт
    Повтор про одну операцию одному админу — не чаще
    _STUCK_ALERT_REPEAT_S, и это окно переживает рестарт процесса.

    ТРЕТИЙ КЛАСС — ПРОБЕЛ ПЕРВЫХ ДВУХ. Отложенные операции исключены из
    «ожидает» намеренно (условие `scheduled_for <= now()` ниже): ждать своего
    срока — штатно. Но тем же полем пользуются ВСЕ пути откладывания —
    флуд-пауза (`_defer_op_for_flood`, до 48 часов), повтор после ошибки,
    пауза предохранителя, — и каждый переносит срок вперёд. Значит операция,
    которую откладывают снова и снова, под критерий «застряла» не попадает
    НИКОГДА: сколько бы суток она ни висела, её срок всегда в будущем.
    Владельцу об этом говорят один раз, при первом откладывании; дальше
    тишина, хотя работа не идёт.

    Своё законное ожидание от нашего откладывания отличает причина: срок,
    выбранный ВЛАДЕЛЬЦЕМ («запусти в пятницу»), ставится при постановке и
    приходит без `last_error`; срок, который перенесли мы, всегда приходит с
    причиной. Поэтому операция владельца, запланированная на месяц вперёд, не
    объявляется, а наша, откладываемая четвёртые сутки, — объявляется, и
    вместе с причиной: «застряла» без причины — это повод отменить и запустить
    заново, то есть добрать ограничений.
    """
    try:
        rows = await pool.fetch(
            f"""SELECT id, op_type, status, owner_id,
                      -- Причина — общим выражением по ОБЕИМ колонкам:
                      -- `last_error` в одиночку делал алерт слепым на
                      -- терминальную причину из `error_msg` (стережёт
                      -- tests/test_operation_reason_is_shown_everywhere).
                      {_w.op_status.sql_error_reason()} AS reason,
                      (scheduled_for IS NOT NULL AND scheduled_for > now())
                          AS postponed,
                      EXTRACT(EPOCH FROM (now() - COALESCE(started_at, created_at)))/60 AS age_min
               FROM operation_queue
               WHERE (status='pending'
                        AND created_at < now() - make_interval(mins => $1)
                        -- Отложенные операции (напр. инвайт «продолжим завтра»,
                        -- повтор после cooldown) ЖДУТ scheduled_for и НЕ застряли.
                        -- Поллер их тоже пропускает (scheduled_for <= now()); без
                        -- этого условия каждая продолжающаяся операция сыпала
                        -- ложным алертом «застряла» админам (с чужими owner_id).
                        AND (scheduled_for IS NULL OR scheduled_for <= now()))
                  OR (status='running'  AND started_at < now() - make_interval(mins => $2))
                  -- Третий класс: срок переносим МЫ, и уже сутками (см. докстринг).
                  OR (status NOT IN {_w.op_status.sql_terminal_list()}
                        AND created_at < now() - make_interval(hours => $3)
                        AND scheduled_for > now()
                        -- Та же причина, что и в выборке: по одной колонке
                        -- третий класс пропускал операции, у которых причина
                        -- легла в error_msg.
                        AND {_w.op_status.sql_error_reason()} IS NOT NULL)
               ORDER BY age_min DESC
               LIMIT 20""",
            _w._STUCK_PENDING_MIN, _w._LONG_RUNNING_MIN, _w._POSTPONED_TOO_LONG_H,
        )
    except Exception as e:
        _w.log_exc_swallow(_w.log, f"op_worker alerts query error: {e}")
        return

    # Активно исполняющиеся в этом процессе running-операции НЕ застряли: они живут
    # в _active_op_ids — тот же критерий, по которому _watchdog_stale их НЕ сбрасывает.
    # Без этой отсечки здоровый долгий mass_invite (пейсинг часами, чтобы не ловить
    # баны) метился «застрял», и админу уходил ложный алерт с чужим owner_id и
    # угрозой «running зависло → будет авто-сброшено» — хотя сброса не будет
    # (операция активна). Тот же класс, что уже закрытый ложняк по отложенным
    # pending: сообщаем только о реально брошенных running (сирота после падения
    # воркера), которые вотчдог и правда сбросит.
    async with _w._active_lock:
        active_now: frozenset[int] = frozenset(_w._active_op_ids)
    rows = [
        r for r in rows
        if not (r["status"] == "running" and int(r["id"]) in active_now)
    ]

    if not rows:
        return
    _w.log.warning("op_worker: %d stuck operations detected: %s",
                len(rows), [(int(r["id"]), r["status"]) for r in rows])

    try:
        from bot.utils.subscription import platform_alert_recipients
        admin_ids = await platform_alert_recipients(pool)
    except Exception:
        _w.log.debug('platform_alert_recipients fallback: returning empty set')
        admin_ids = set()
    if not admin_ids:
        # Список админов пуст — алерт НЕ помечаем объявленным: иначе он
        # потерялся бы навсегда, хотя никому не ушёл.
        return

    for aid in admin_ids:
        # Окно у каждого админа своё: админ, которому доставка не удалась,
        # получит алерт на следующем круге, а не потеряет его из-за соседа.
        new_rows = []
        for r in rows:
            try:
                if await _w.db.notify_dedup_ok(
                    pool, aid, f"op-stuck-alert:{int(r['id'])}",
                    _w._STUCK_ALERT_REPEAT_S):
                    new_rows.append(r)
            except Exception:
                # Fail-open: сбой анти-повтора не повод молчать о застрявшей
                # операции.
                new_rows.append(r)
        if not new_rows:
            continue
        lines = ["⚠️ <b>Застрявшие операции</b>\n"]
        for r in new_rows[:10]:
            if r["postponed"]:
                icon = "🔁"
            elif r["status"] == "pending":
                icon = "🕐"
            else:
                icon = "⏳"
            lines.append(
                f"{icon} #{r['id']} <code>{r['op_type']}</code> — "
                f"{_w.op_status.label(r['status'])}, {int(r['age_min'])} мин "
                f"(владелец {r['owner_id']})"
            )
            # Причина — только у откладываемых: без неё «застряла» читается
            # как повод отменить и запустить заново, а повторный запуск по
            # флуд-паузе только добирает ограничений.
            if r["postponed"] and r["reason"]:
                lines.append(f"    <i>{str(r['reason'])[:150]}</i>")
        lines.append(
            "\n<i>«ожидает» не разбирается → проверьте воркер и тип операции; "
            f"«выполняется» зависло → будет авто-сброшено (не более "
            f"{_w._MAX_REVIVES} раз, дальше операция помечается ошибкой); "
            f"🔁 — срок переносим мы больше {_w._POSTPONED_TOO_LONG_H} ч, "
            f"работа не идёт.</i>")
        try:
            await bot.send_message(aid, "\n".join(lines), parse_mode="HTML")
        except Exception:
            _w.log_exc_swallow(_w.log, f"op_worker alert send to {aid} failed")
            # Отметки заняты ДО отправки (иначе два круга подряд объявили бы
            # одно и то же), поэтому у неудачной доставки нужен путь назад:
            # иначе алерт о застрявших операциях пропадал на всё окно, а
            # докстринг окна обещает ровно обратное — «потерянный алерт
            # вернётся, пока операция ещё застрявшая».
            for r in new_rows:
                await _w.db.notify_dedup_forget(
                    pool, aid, f"op-stuck-alert:{int(r['id'])}")


def _protective_alert_text(fresh: list) -> str:
    """Текст тревоги о сбое защиты. ЧИСТАЯ: на входе (name, what, delta).

    Сбой шага обслуживания сам по себе не подтверждает сбой записи,
    недоступность базы или потерю защиты от повторного выполнения.
    """
    delivery_items = [f for f in fresh if f[0] in _w._DELIVERY_FAILURE_COUNTERS]
    avail_items = [f for f in fresh if f[0] in _w._AVAILABILITY_FAILURE_COUNTERS]
    maintenance_items = [f for f in fresh if f[0] in _w._MAINTENANCE_FAILURE_COUNTERS]
    db_items = [f for f in fresh if f[0] not in _w._DELIVERY_FAILURE_COUNTERS
                and f[0] not in _w._AVAILABILITY_FAILURE_COUNTERS
                and f[0] not in _w._MAINTENANCE_FAILURE_COUNTERS]
    if db_items:
        title = "⚠️ <b>Защита не записалась</b>\n"
    elif avail_items:
        title = "⚠️ <b>База не отвечала</b>\n"
    elif maintenance_items:
        title = "⚠️ <b>Сбой обслуживания воркера</b>\n"
    else:
        title = "⚠️ <b>Сообщение не доставлено</b>\n"
    lines = [title]
    for _name, what, delta in db_items + avail_items + maintenance_items + delivery_items:
        lines.append(f"• {what} — {int(delta)} {_w.plural(int(delta), 'раз', 'раза', 'раз')}")
    if db_items:
        lines.append(
            "\n<i>Запись, которая не даёт сделать действие второй раз, не легла "
            "в базу (скорее всего, Postgres был недоступен). Повтор таких "
            "операций может сделать реальное действие дважды — проверьте базу, "
            "прежде чем повторять.</i>")
    if avail_items:
        lines.append(
            "\n<i>Postgres долго не отвечал. Действия из-за этого не "
            "удваиваются: очередь разбирал не больше чем один процесс, а темп "
            "флота ждал базу в памяти. Проверьте доступность базы.</i>")
    if maintenance_items:
        lines.append(
            "\n<i>Сам по себе сбой обслуживания не подтверждает потерю записи "
            "или сбой базы. Проверьте журнал воркера и итог операций с неизвестным "
            "результатом, прежде чем их повторять.</i>")
    if delivery_items:
        lines.append(
            "\n<i>Telegram не принял сообщение с отчётом и после повторных "
            "попыток — очередь доставки повторяла его до суток (сеть, "
            "перегрузка или лимит Telegram). Сама операция при этом "
            "выполнена и её итог записан — повторять её не нужно, результат "
            "виден в карточке операции.</i>")
    return "\n".join(lines)


def _counter_total(counters: dict, name: str) -> float:
    """Сумма счётчика по всем меткам: в срезе имена идут как name{label="..."}."""
    return float(sum(
        v for k, v in counters.items()
        if k == name or k.startswith(name + "{")))


async def _watchdog_alert_channel_expiry(pool: asyncpg.Pool, bot) -> None:
    """Предупредить о скорой немоте защитных тревог, пока это ещё можно доставить.

    ПОЧЕМУ ЭТО ВООБЩЕ НУЖНО. Весь слой защитных отказов кончается одним
    получателем: `platform_alert_recipients` = `ADMIN_IDS` ∪ живые сессии
    админки. В обычной установке `ADMIN_IDS` не задан (так и написано в
    докстринге этой двери), то есть единственный получатель — сессия админки.
    А она живёт `ADMIN_SESSION_TTL_HOURS` (по умолчанию 30 дней) с последнего
    входа секретной фразой и истекает САМА.

    В день истечения немыми становятся сразу все защитные тревоги: сбой
    предзаписи дедупа инвайта, не поставленная пауза опасного аккаунта,
    отменённая защитная запись. Счётчик
    `infragram_protective_alerts_no_recipient_total` это зафиксирует, но
    прочитать его будет некому — ровно потому, что читателя не осталось.

    Значит сказать об этом можно только ЗАРАНЕЕ, пока доступ ещё жив и
    сообщение ещё доставляется. Это и есть единственное окно, и сторож смотрит
    в него: постоянного получателя нет, последняя сессия истекает на днях —
    один раз в сутки говорим об этом и даём оба выхода.

    Молчит, когда предупреждать не о чем: есть постоянный получатель (канал не
    истекает), до истечения ещё далеко, или получателей уже нет вовсе — это
    случай счётчика выше, а не этого сторожа.
    """
    if bot is None:
        return
    try:
        from bot.utils.subscription import (
            permanent_alert_recipients,
            platform_alert_recipients,
        )

        # Получателей берём ТОЛЬКО у общей двери — узкий список не включает
        # вошедших в админку по секрету (храповик
        # tests/test_a_protective_alert_reaches_someone.py).
        recipients = set(await platform_alert_recipients(pool) or ())
        # А «кто из них не истекает» — у своей двери. Соблазн вычесть
        # сессионных из всех получателей обманчив: у аккуратного владельца id
        # в ADMIN_IDS и вход в админку — один и тот же человек, разница
        # множеств пуста, и сторож решил бы, что постоянного получателя нет.
        # Владелец получал бы предупреждение о немоте канала, который не
        # замолкает вообще, а ложная тревога здесь дороже молчания.
        permanent = set(permanent_alert_recipients() or ())
    except Exception as e:
        _w.log_exc_swallow(_w.log, f"op_worker: получатели защитных тревог не прочитались: {e}")
        return
    if not recipients:
        # Сообщать уже некому: об этом говорит
        # infragram_protective_alerts_no_recipient_total, а не этот сторож.
        return
    if permanent:
        # Есть получатель, который не истекает — канал надёжен.
        return
    row = await _w._safe_fetchrow(
        pool,
        "SELECT MAX(expires_at) AS last FROM platform_admin_sessions "
        "WHERE expires_at > now()",
        log_ctx="[alert_channel_expiry]")
    last = row["last"] if row is not None else None
    if last is None:
        return
    import datetime as _dt_ace

    try:
        left_s = (last - _dt_ace.datetime.now(last.tzinfo)).total_seconds()
    except Exception as e:
        _w.log_exc_swallow(_w.log, f"op_worker: срок сессии админки не разобрался: {e}")
        return
    if left_s > _w._ALERT_CHANNEL_WARN_DAYS * 86400:
        return
    _days = int(left_s // 86400)
    _when = f"через {_days} дн." if _days >= 1 else "менее чем через сутки"
    text = (
        "⚠️ <b>Защитные тревоги скоро станут немыми</b>\n\n"
        f"Доступ в админку истекает {_when}, и других получателей нет: "
        "<code>ADMIN_IDS</code> не задан. После истечения сообщения о сбоях "
        "защиты — незаписанный дедуп инвайта, не поставленная пауза опасного "
        "аккаунта и остальные — уйдут в пустоту, и узнать о них будет негде."
        "\n\nЧто сделать, любое из двух:\n"
        "• снова войти в админку секретной фразой — доступ продлится;\n"
        "• задать <code>ADMIN_IDS</code> своим Telegram-id в переменных "
        "окружения — тогда тревоги будут уходить всегда, независимо от входов."
    )
    for aid in sorted(int(a) for a in recipients):
        try:
            if not await _w.db.notify_dedup_ok(
                    pool, int(aid), "alert-channel-expiry", _w._ALERT_CHANNEL_REPEAT_S):
                continue
        except Exception:
            # Fail-open: сбой анти-повтора не повод молчать о скорой немоте.
            pass
        try:
            await bot.send_message(int(aid), text, parse_mode="HTML")
            _w._reliability_metric("infragram_alert_channel_expiry_warnings_total")
        except Exception:
            _w.log_exc_swallow(
                _w.log, f"op_worker: предупреждение о немоте тревог не ушло {aid}")
            # Окно анти-повтора уже занято — вернуть, иначе следующая попытка
            # будет только через сутки.
            try:
                await _w.db.notify_dedup_forget(pool, int(aid), "alert-channel-expiry")
            except Exception:
                pass


# Импорт ядра в конце модуля: op_worker сам импортирует этот модуль в конце своего,
# так что порядок импорта любой.
from services import op_worker as _w  # noqa: E402
