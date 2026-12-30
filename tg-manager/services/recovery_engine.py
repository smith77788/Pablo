"""EPOCH VI: Recovery Engine — ядро самовосстановления инфраструктуры.

Обнаруживает, локализует и устраняет сбои автономно:
  - AccountRecovery   — исключение деградировавших аккаунтов, перераспределение
  - ProxyRecovery     — понижение приоритета нерабочих прокси, переназначение
  - SessionRecovery   — переподключение зависших/устаревших сессий
  - QueueRecovery     — восстановление зависших операций
  - OperationRecovery — возобновление операций после сбоя

Цикл: каждые 15 минут. Все действия логируются в recovery_events.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field

import asyncpg
from services.logger import log_exc_swallow


log = logging.getLogger(__name__)

# Порог для авто-исключения аккаунта из ротации
_ACCOUNT_FAIL_RATE_THRESHOLD = 0.70  # 70% ошибок за последние 24ч → исключить
_ACCOUNT_MIN_OPS_FOR_DECISION = 5  # минимум операций для вывода
_ACCOUNT_TRUST_CRITICAL = 0.25  # trust ниже этого → немедленно исключить
_PROXY_FAIL_RATE_THRESHOLD = 0.60  # 60% ошибок прокси → переназначить
# Сторож зависших операций в этом движке — СТРАХОВКА ПОСЛЕ собственного таймаута
# операции, а не конкурент ему. У op_worker каждый прогон идёт под
# asyncio.wait_for(timeout_for(op_type, _OP_TIMEOUT_DEFAULT_S)) — то есть живая
# операция не может идти дольше своего потолка: она либо закончится, либо её
# снимет таймаут и переведёт в повтор/failed штатным путём. Значит всё, что
# меньше этого потолка, — не «зависло», а «ещё работает».
#
# Здесь стояло жёсткое 90 минут при потолке операции 6 часов. Массовой операции
# идти часами — норма (пейсинг против банов), поэтому под этот порог попадала
# именно ЗДОРОВАЯ работа: её возвращали в pending, поллер тут же забирал её
# снова, и та же массовая операция шла ВТОРЫМ прогоном по тем же аккаунтам —
# ровно тот класс двойного исполнения, от которого всё остальное бережётся
# (аренда аккаунтов, дедуп в шине, отсечка _active_op_ids у вотчдога). Плюс
# у исправной операции сгорала единица retry_count.
_QUEUE_STUCK_GRACE_MIN = 30  # запас поверх потолка операции
_QUEUE_STUCK_MIN_FLOOR = 90  # ниже этого порог не опускаем ни при каких env
_RECOVERY_INTERVAL = 900  # 15 минут между полными циклами
_COOLDOWN_RECOVERY_HOURS = 4  # куллдаун для восстановленного аккаунта

# In-memory: owner_id → {account_id → last_recovery_ts}
_last_account_recovery: dict[int, dict[int, float]] = {}
_last_proxy_recovery: dict[int, dict[int, float]] = {}


# ─── Результат действия по восстановлению ─────────────────────────────────────


@dataclass
class RecoveryAction:
    recovery_type: str  # account | proxy | session | queue | operation
    target_type: str  # account | proxy | operation
    target_id: int | None
    action: str  # exclude | reassign | cooldown | restart | resume
    severity: str  # info | warning | critical
    owner_id: int
    details: dict = field(default_factory=dict)
    outcome: dict = field(default_factory=dict)
    status: str = "pending"


# ─── Слова для владельца ──────────────────────────────────────────────────────
#
# Коды самопочинок владелец видеть не должен: у него в журнале стояли
# английские «resume», «fail», «report_unavailable» — словарь экрана знал лишь
# часть кодов, а остальные падали в запасной вариант «как есть». Слова живут
# здесь, рядом с кодами, чтобы бот и мини-апп говорили одно и то же, а новый
# код было видно сразу (tests/test_no_english_recovery_words.py).

TYPE_RU = {
    "account": "аккаунт",
    "proxy": "прокси",
    "session": "сессия",
    "queue": "очередь",
    "operation": "операция",
}

ACTION_RU = {
    "cooldown": "поставлено на охлаждение",
    "reassign": "переназначено",
    "escalate": "передано владельцу",
    "retry": "перезапущено",
    "pause": "приостановлено",
    "resume": "снято с паузы",
    "fail": "помечено неудачей",
    "exclude": "выведено из работы",
    "restart": "перезапущено",
    "report_unfinished": "требует проверки, не восстановлено",
    "report_unavailable": "проверить не удалось",
}


def action_ru(action: str) -> str:
    """Действие словами. ЧИСТАЯ. Незнакомый код — честно «неизвестно»."""
    code = str(action or "")
    return ACTION_RU.get(code) or (f"неизвестное действие ({code})" if code
                                   else "действие не записано")


def type_ru(kind: str) -> str:
    """Что чинили, словами. ЧИСТАЯ."""
    code = str(kind or "")
    return TYPE_RU.get(code) or (f"неизвестный узел ({code})" if code else "узел")


def about(row) -> str:
    """Про ЧТО именно запись: имя из подробностей, иначе номер. ЧИСТАЯ.

    В журнале мини-аппа стояли только вид и действие: «операция ·
    перезапущено» — а какая именно, видно не было. Бот имя показывает, и
    расхождение приходилось держать в голове.
    """
    d = row.get("details") if isinstance(row, dict) else None
    if isinstance(d, str):
        try:
            d = json.loads(d)
        except ValueError:
            d = None
    if isinstance(d, dict):
        label = str(d.get("label") or d.get("op_type") or "").strip()
        if label:
            return label[:120]
    tid = (row or {}).get("target_id")
    return f"№{int(tid)}" if isinstance(tid, int) else ""


# ─── Основной оркестратор ─────────────────────────────────────────────────────


async def run_full_recovery(pool: asyncpg.Pool, bot) -> list[RecoveryAction]:
    """Запустить все восстановительные анализаторы параллельно для всех владельцев."""
    try:
        owner_rows = await pool.fetch(
            "SELECT DISTINCT owner_id FROM tg_accounts WHERE is_active=TRUE"
        )
    except Exception as e:
        log.debug("recovery_engine: get owners failed: %s", e)
        return []

    actions: list[RecoveryAction] = []
    for row in owner_rows:
        owner_id = row["owner_id"]
        try:
            owner_actions = await _recover_owner(pool, bot, owner_id)
            actions.extend(owner_actions)
        except Exception as e:
            log.debug("recovery_engine: owner=%d failed: %s", owner_id, e)

    return actions


async def _recover_owner(
    pool: asyncpg.Pool, bot, owner_id: int, *, report_trigger: str = 'auto',
) -> list[RecoveryAction]:
    tasks = [
        _account_recovery(pool, bot, owner_id),
        _proxy_recovery(pool, bot, owner_id),
        _queue_recovery(pool, bot, owner_id),
        _operation_recovery(pool, bot, owner_id, report_trigger=report_trigger),
    ]
    results = await asyncio.gather(*tasks, return_exceptions=True)

    actions: list[RecoveryAction] = []
    for r in results:
        if isinstance(r, asyncio.CancelledError):
            raise r
        elif isinstance(r, list):
            actions.extend(r)
        elif isinstance(r, BaseException):
            log.debug("recovery_engine sub-task failed owner=%d: %s", owner_id, r)

    return actions


async def recover_now(pool: asyncpg.Pool, owner_id: int) -> list[RecoveryAction]:
    """Ручной прогон самопочинки по одному владельцу — ЕДИНСТВЕННАЯ дверь для UI.

    И бот («Здоровье инфраструктуры»), и мини-апп зовут её, а не `_recover_owner`
    напрямую: иначе у двух поверхностей разъезжается `report_trigger`, и записи
    в `recovery_events` перестают отличать ручной прогон от фонового. Бота здесь
    нет намеренно — сообщения о находках владельцу отправлять не надо, он сам
    смотрит на результат прогона.
    """
    return await _recover_owner(pool, None, owner_id, report_trigger="manual")


# ─── Account Recovery ─────────────────────────────────────────────────────────


async def _account_recovery(
    pool: asyncpg.Pool, bot, owner_id: int
) -> list[RecoveryAction]:
    """Обнаруживает деградировавшие аккаунты и автоматически их исключает."""
    actions: list[RecoveryAction] = []

    # 1. Аккаунты с критически низким trust_score → принудительный кулдаун
    try:
        critical_trust = await pool.fetch(
            """SELECT id, COALESCE(first_name, phone, 'id'||id::text) AS label,
                      trust_score, cooldown_until
               FROM tg_accounts
               WHERE owner_id=$1
                 AND is_active=TRUE
                 AND COALESCE(trust_score, 1.0) < $2
                 AND (cooldown_until IS NULL OR cooldown_until < NOW())
               ORDER BY trust_score ASC
               LIMIT 10""",
            owner_id,
            _ACCOUNT_TRUST_CRITICAL,
        )
        for acc in critical_trust:
            acc_id = acc["id"]
            now = time.time()
            last = _last_account_recovery.get(owner_id, {}).get(acc_id, 0)
            if now - last < 3600 * 6:  # не трогать чаще раза в 6ч
                continue

            cooldown_hours = _COOLDOWN_RECOVERY_HOURS
            # Через общую дверь: пауза только продлевается. Запись «NOW() + N
            # часов» затирала более длинную паузу — например суточную за
            # PeerFlood, — и восстановление само возвращало в работу аккаунт,
            # который Telegram отметил за спам.
            from services import flood_engine as _fe_cd

            # Запись не легла — поведение прежнее: действие восстановления не
            # объявляем, иначе владелец прочитал бы про паузу, которой нет.
            if not await _fe_cd.apply_cooldown(
                    pool, acc_id, cooldown_hours * 3600,
                    reason="recovery cooldown", flood=False, set_status=False,
                    owner_id=owner_id):
                continue

            _last_account_recovery.setdefault(owner_id, {})[acc_id] = now

            action = RecoveryAction(
                recovery_type="account",
                target_type="account",
                target_id=acc_id,
                action="cooldown",
                severity="critical",
                owner_id=owner_id,
                details={
                    "trust_score": float(acc.get("trust_score") or 0),
                    "label": acc["label"],
                    "reason": "trust_below_critical_threshold",
                },
                outcome={
                    "cooldown_hours": cooldown_hours,
                    "action": "forced_cooldown_applied",
                },
                status="success",
            )
            actions.append(action)
            await _log_recovery_event(pool, action)
            log.info(
                "recovery_engine: account %s (owner=%d) → forced cooldown %dh (trust=%.2f)",
                acc["label"],
                owner_id,
                cooldown_hours,
                acc.get("trust_score") or 0,
            )
    except Exception as e:
        log.debug("recovery account critical trust: %s", e)

    # 2. Аккаунты с высоким fail rate за 24ч (по operation_queue)
    try:
        high_fail = await pool.fetch(
            # Доля сбоев считается по infra_memory_accounts — единственному
            # месту, где продукт ведёт счёт удач и сбоев ПО АККАУНТУ. Прежний
            # запрос брал её из operation_queue.account_id, а такой колонки
            # нет: очередь хранит операцию владельца, а не аккаунт. Запрос
            # падал всегда, except писал строчку в debug — и эта ветка
            # авто-восстановления не срабатывала ни разу.
            """SELECT im.account_id,
                      COALESCE(a.first_name, a.phone, 'id'||im.account_id::text) AS label,
                      SUM(im.failures) AS fails,
                      SUM(im.successes + im.failures) AS total,
                      SUM(im.failures)::float
                        / NULLIF(SUM(im.successes + im.failures), 0) AS fail_rate
               FROM infra_memory_accounts im
               JOIN tg_accounts a ON a.id=im.account_id AND a.owner_id=$1
               WHERE im.last_failure_at > NOW() - INTERVAL '24 hours'
                 AND a.is_active=TRUE
                 AND (a.cooldown_until IS NULL OR a.cooldown_until < NOW())
               GROUP BY im.account_id, a.first_name, a.phone
               HAVING SUM(im.successes + im.failures) >= $2
                  AND SUM(im.failures)::float
                      / NULLIF(SUM(im.successes + im.failures), 0) >= $3
               ORDER BY fail_rate DESC
               LIMIT 5""",
            owner_id,
            _ACCOUNT_MIN_OPS_FOR_DECISION,
            _ACCOUNT_FAIL_RATE_THRESHOLD,
        )
        for acc in high_fail:
            acc_id = acc["account_id"]
            now = time.time()
            last = _last_account_recovery.get(owner_id, {}).get(acc_id, 0)
            if now - last < 3600 * 3:
                continue

            cooldown_h = 2
            try:
                await pool.execute(
                    "UPDATE tg_accounts SET cooldown_until=NOW()+($1 * INTERVAL '1 hour') "
                    "WHERE id=$2 AND owner_id=$3 AND (cooldown_until IS NULL OR cooldown_until<NOW())",
                    cooldown_h,
                    acc_id,
                    owner_id,
                )
            except Exception as e:
                log.debug("recovery: high fail cooldown failed acc=%d: %s", acc_id, e)
                continue

            _last_account_recovery.setdefault(owner_id, {})[acc_id] = now

            action = RecoveryAction(
                recovery_type="account",
                target_type="account",
                target_id=acc_id,
                action="cooldown",
                severity="warning",
                owner_id=owner_id,
                details={
                    "label": acc["label"],
                    "fail_rate": round(float(acc.get("fail_rate") or 0), 3),
                    "fails": acc["fails"],
                    "total": acc["total"],
                    "reason": "high_fail_rate_24h",
                },
                outcome={"cooldown_hours": cooldown_h, "action": "temporary_cooldown"},
                status="success",
            )
            actions.append(action)
            await _log_recovery_event(pool, action)
            log.info(
                "recovery_engine: account %s → cooldown %dh (fail_rate=%.0f%%, %d/%d ops)",
                acc["label"],
                cooldown_h,
                (acc.get("fail_rate") or 0) * 100,
                acc["fails"],
                acc["total"],
            )
    except Exception as e:
        log.debug("recovery account high fail: %s", e)

    return actions


# ─── Proxy Recovery ────────────────────────────────────────────────────────────


async def _proxy_recovery(
    pool: asyncpg.Pool, bot, owner_id: int
) -> list[RecoveryAction]:
    """Обнаруживает сбойные прокси и снижает их приоритет / переназначает аккаунты."""
    actions: list[RecoveryAction] = []

    try:
        # Прокси с высоким fail rate за последние 6 часов (минимум 5 проверок)
        bad_proxies = await pool.fetch(
            """SELECT pql.proxy_id,
                      up.label,
                      COUNT(*) AS total_checks,
                      COUNT(*) FILTER (WHERE NOT pql.success) AS fails,
                      COUNT(*) FILTER (WHERE NOT pql.success)::float / NULLIF(COUNT(*),0) AS fail_rate,
                      AVG(pql.latency_ms) AS avg_latency
               FROM proxy_quality_log pql
               JOIN user_proxies up ON up.id=pql.proxy_id AND up.owner_id=$1
               WHERE pql.checked_at > NOW() - INTERVAL '6 hours'
               GROUP BY pql.proxy_id, up.label
               HAVING COUNT(*) >= 5
                  AND COUNT(*) FILTER (WHERE NOT pql.success)::float / NULLIF(COUNT(*),0) >= $2
               ORDER BY fail_rate DESC
               LIMIT 5""",
            owner_id,
            _PROXY_FAIL_RATE_THRESHOLD,
        )
        for prx in bad_proxies:
            proxy_id = prx["proxy_id"]
            now = time.time()
            last = _last_proxy_recovery.get(owner_id, {}).get(proxy_id, 0)
            if now - last < 3600 * 2:
                continue

            # Найти аккаунты использующие этот прокси
            affected = await pool.fetch(
                "SELECT id FROM tg_accounts WHERE owner_id=$1 AND proxy_id=$2 AND is_active=TRUE",
                owner_id,
                proxy_id,
            )

            # Найти другой рабочий прокси для переназначения
            alt_proxy = await pool.fetchrow(
                """SELECT up.id FROM user_proxies up
                   LEFT JOIN (
                       SELECT proxy_id, AVG(CASE WHEN success THEN 1.0 ELSE 0.0 END) AS sr
                       FROM proxy_quality_log WHERE checked_at > NOW() - INTERVAL '2 hours'
                       GROUP BY proxy_id HAVING COUNT(*) >= 3
                   ) pql ON pql.proxy_id = up.id
                   WHERE up.owner_id=$1
                     AND up.id != $2
                     -- не переназначать на заведомо мёртвый прокси (авто-деактивирован
                     -- или последняя проверка провалена); непроверенные (NULL) — годны
                     AND COALESCE(up.is_active, TRUE) = TRUE
                     AND COALESCE(up.is_alive, TRUE) = TRUE
                   ORDER BY COALESCE(pql.sr, 0.5) DESC
                   LIMIT 1""",
                owner_id,
                proxy_id,
            )

            reassigned = 0
            if alt_proxy and affected:
                try:
                    await pool.execute(
                        "UPDATE tg_accounts SET proxy_id=$1 WHERE id=ANY($2)",
                        alt_proxy["id"],
                        [a["id"] for a in affected],
                    )
                    reassigned = len(affected)
                except Exception as e:
                    log.debug(
                        "recovery proxy reassign failed proxy=%d: %s", proxy_id, e
                    )

            _last_proxy_recovery.setdefault(owner_id, {})[proxy_id] = now

            action = RecoveryAction(
                recovery_type="proxy",
                target_type="proxy",
                target_id=proxy_id,
                action="reassign",
                severity="warning",
                owner_id=owner_id,
                details={
                    "label": prx.get("label", f"proxy#{proxy_id}"),
                    "fail_rate": round(float(prx.get("fail_rate") or 0), 3),
                    "total_checks": prx["total_checks"],
                    "avg_latency_ms": round(float(prx.get("avg_latency") or 0)),
                    "affected_accounts": len(affected),
                },
                outcome={
                    "accounts_reassigned": reassigned,
                    "new_proxy_id": alt_proxy["id"] if alt_proxy else None,
                },
                status="success" if reassigned > 0 else "skipped",
            )
            actions.append(action)
            await _log_recovery_event(pool, action)
            log.info(
                "recovery_engine: proxy %s (fail_rate=%.0f%%) → reassigned %d accounts",
                prx.get("label", proxy_id),
                (prx.get("fail_rate") or 0) * 100,
                reassigned,
            )
    except Exception as e:
        log.debug("proxy_recovery failed owner=%d: %s", owner_id, e)

    return actions


# ─── Queue Recovery ────────────────────────────────────────────────────────────


def _queue_stuck_minutes() -> int:
    """Через сколько минут 'running' операция считается зависшей.

    Отсчёт идёт ОТ потолка одного прогона (op_worker._OP_TIMEOUT_DEFAULT_S плюс
    штучные timeout_sec в OP_REGISTRY), а не от произвольного числа: пока потолок
    не вышел, операция не зависла — она работает, и снимет её собственный
    asyncio.wait_for исполнителя. Потолок читается на каждом цикле, потому что
    OP_TIMEOUT_SEC задаётся переменной окружения и может отличаться от дефолта.
    """
    cap_s = 0
    try:
        from services import op_worker as _ow

        cap_s = int(getattr(_ow, "_OP_TIMEOUT_DEFAULT_S", 0) or 0)
    except Exception:
        cap_s = 0
    try:
        from services import operation_bus as _obus

        for meta in (getattr(_obus, "OP_REGISTRY", {}) or {}).values():
            try:
                cap_s = max(cap_s, int((meta or {}).get("timeout_sec") or 0))
            except (TypeError, ValueError):
                continue
    except Exception:
        pass
    return max(_QUEUE_STUCK_MIN_FLOOR, cap_s // 60 + _QUEUE_STUCK_GRACE_MIN)


async def _active_op_ids_here() -> frozenset[int] | None:
    """Операции, которые ЭТОТ процесс прямо сейчас реально выполняет.

    Тот же критерий, по которому op_worker._watchdog_stale их НЕ сбрасывает, а
    _watchdog_alerts — не считает застрявшими. Без него этот движок оставался
    единственным местом, которое возвращало РАБОТАЮЩУЮ операцию в очередь.

    None — «сведений нет» (сбой чтения реестра). В этом случае не трогаем
    ничего: цена ложного сброса — второй прогон массовой операции по живым
    аккаунтам, цена паузы — минуты до следующего цикла восстановления.
    """
    try:
        from services import op_worker as _ow

        async with _ow._active_lock:
            return frozenset(int(i) for i in _ow._active_op_ids)
    except Exception as e:
        log.warning(
            "recovery_engine: не удалось прочитать реестр активных операций (%s) "
            "— сброс зависших пропущен на этом цикле", e,
        )
        return None


_QUEUE_OBSERVATION_MATCH = """
    id=$1 AND owner_id=$2
    AND started_at IS NOT DISTINCT FROM $3
    AND claimed_by IS NOT DISTINCT FROM $4
    AND retry_count IS NOT DISTINCT FROM $5
    AND max_retries IS NOT DISTINCT FROM $6
    AND done_items IS NOT DISTINCT FROM $7
    AND total_items IS NOT DISTINCT FROM $8
    AND pause_requested=$9
    AND (claimed_by IS NULL OR claimed_by=$10)
"""


def _queue_observation_args(op, owner_id: int, worker_id: str) -> tuple:
    return (op["id"], owner_id, op["started_at"], op["claimed_by"],
            op["retry_count"], op["max_retries"], op["done_items"],
            op["total_items"], op["pause_requested"], worker_id)


async def _dead_letter_op(pool, observation: tuple, stuck_min: int,
                          retry: int, max_ret: int) -> tuple[str, str] | None:
    """Закрывает зависшую операцию, исчерпавшую повторы, — ЧЕСТНЫМ исходом.

    Это четвёртый путь закрытия операции в продукте (после двух сторожей
    op_worker и голодания флота), и он единственный писал 'failed' вслепую:
    операция взяла 203 цели из 380, зависла — владелец всё равно читал
    «не запустилась». Исход решают счётчики журнала, а не место закрытия.

    Тем же вслепую терялись метрика, событие шины и журнал соответствия: этот
    путь не ходил через единственную дверь `_announce_op_outcome`, поэтому
    операция исчезала из статистики целиком, как будто её не было.

    `started_at` здесь НЕ обнуляем (в отличие от возврата в очередь): строка
    терминальная, и время старта — единственный источник длительности для
    метрики и карточки.

    Возвращает (итоговый статус, текст причины) либо None, если строку уже
    закрыл кто-то другой.
    """
    from services import op_status as _ost
    from services import op_worker as _ow

    op_id, owner_id = observation[:2]
    try:
        import json as _json

        from services.op_errors import _normalize_result

        # A missing journal read is not evidence that no targets finished.
        ok_n, failed_n = await _ow._journal_counters(pool, op_id, recovery_owner_id=owner_id)
        msg = (f"Остановлена автоматически: операция не отвечала {stuck_min} мин "
               f"и исчерпала повторы ({retry} из {max_ret}).")
        if ok_n:
            msg += f" Успешно обработано целей: {ok_n}."
        summary = (f"⚠️ Успело {ok_n}, остальные цели остались незакрытыми: "
                   f"операция не отвечала {stuck_min} мин"
                   if ok_n else
                   f"❌ Не запустилась: не отвечала {stuck_min} мин")
        # Пока итог не готов, строка остаётся running. Другой читатель
        # никогда не увидит промежуточное failed без сохранённого результата.
        async with pool.acquire() as conn, conn.transaction():
            info = await conn.fetchrow(
                """SELECT op_type, params, done_items, total_items,
                          EXTRACT(EPOCH FROM (COALESCE(finished_at, now()) - started_at)) AS dur_s
                     FROM operation_queue
                    WHERE status='running' AND """ + _QUEUE_OBSERVATION_MATCH + " FOR UPDATE",
                *observation,
            )
            if not info:
                return None
            op_type = info["op_type"] or "unknown"
            params = info["params"]
            if isinstance(params, str):
                try:
                    params = _json.loads(params)
                except (TypeError, ValueError):
                    params = None
            if not isinstance(params, dict):
                params = {}
            status = _ost.classify_final(
                _ost.FAILED, ok=ok_n, failed=failed_n,
                done_items=info["done_items"], total_items=info["total_items"])
            try:
                dur_s = float(info["dur_s"]) if info["dur_s"] is not None else None
            except (TypeError, ValueError):
                dur_s = None
            result = _normalize_result(
                {"status": status, "ok": ok_n, "failed": failed_n,
                 "reason": msg, "summary": summary},
                op_type, dur_s or 0.0)
            write = await conn.execute(
                """UPDATE operation_queue
                      SET status=$11, error_msg=$12, last_error=$12,
                          finished_at=COALESCE(finished_at, now()),
                          acct_wait_since=NULL, result=$13::jsonb
                    WHERE status='running' AND """ + _QUEUE_OBSERVATION_MATCH,
                *observation, status, msg, _json.dumps(result, ensure_ascii=False),
            )
            if write != "UPDATE 1":
                return None
    except Exception as e:
        # Не угадываем исход COMMIT и не объявляем результат без SQL-подтверждения.
        log.warning("recovery: итог операции op=%d не подтверждён: %s", op_id, type(e).__name__)
        return None
    try:
        await _ow._announce_op_outcome(
            pool, op_id, owner_id, op_type, params, status, ok_n, failed_n,
            summary=summary, duration_s=dur_s)
    except Exception as e:
        log.debug("recovery: итог операции op=%d не объявлен: %s", op_id, e)
    return status, msg


async def _queue_recovery(
    pool: asyncpg.Pool, bot, owner_id: int
) -> list[RecoveryAction]:
    """Обнаруживает зависшие операции в статусе 'running' и восстанавливает их."""
    from services import op_worker as _ow

    actions: list[RecoveryAction] = []
    # A different worker's claim is not ours to take over here. The
    # authoritative executor watchdog handles those, not this owner sweep.
    worker_id = _ow._WORKER_ID

    active_here = await _active_op_ids_here()
    if active_here is None:
        return actions
    active_list = [int(i) for i in active_here] or None
    stuck_after_min = _queue_stuck_minutes()

    try:
        stuck = await pool.fetch(
            # account_id в operation_queue нет — очередь принадлежит владельцу,
            # а не аккаунту; дальше по коду оно и не используется.
            """SELECT id, op_type, retry_count, started_at, claimed_by,
                      done_items, total_items, pause_requested, max_retries,
                      EXTRACT(EPOCH FROM (NOW() - started_at)) / 60 AS stuck_minutes
               FROM operation_queue
               WHERE owner_id=$1
                 AND status='running'
                 AND started_at < NOW() - ($2 * INTERVAL '1 minute')
                 AND ($3::bigint[] IS NULL OR id != ALL($3::bigint[]))
                 AND (claimed_by IS NULL OR claimed_by=$4)
               ORDER BY stuck_minutes DESC
               LIMIT 10""",
            owner_id,
            stuck_after_min,
            active_list,
            worker_id,
        )
        for op in stuck:
            op_id = op["id"]
            stuck_min = round(float(op.get("stuck_minutes") or 0))
            retry = op.get("retry_count") or 0
            # Ноль — «не повторять»: `or 3` возвращал зависшую операцию в
            # очередь трижды, хотя её тип ретраи отключил осознанно.
            max_ret = (3 if op.get("max_retries") is None
                       else int(op.get("max_retries")))

            # Пауза владельца важнее бюджета повторов: для найденной
            # осиротевшей попытки ни новый запуск, ни финал не нужны.
            if op["pause_requested"]:
                new_status = "paused"
                new_msg = "Пауза владельца сохранена при восстановлении операции."
                action_name = "pause"
            elif retry < max_ret:
                new_status = "pending"
                # Exponential backoff: 60s, 120s, 240s, ... capped at 30min
                backoff_s = min(60 * (2 ** retry), 1800)
                new_msg = (f"Операция не отвечала {stuck_min} мин — "
                           f"возобновим автоматически через "
                           f"{max(1, round(backoff_s / 60))} мин")
                action_name = "resume"
            else:
                # Текст владельцу — по-русски и без жаргона: он читает его в
                # карточке операции. Раньше здесь было «retry_count=3/3 —
                # помечена как failed (dead letter)».
                new_status = "failed"
                backoff_s = 0
                new_msg = ""
                action_name = "fail"

            observation = _queue_observation_args(op, owner_id, worker_id)
            try:
                if new_status == "paused":
                    result = await pool.execute(
                        """UPDATE operation_queue
                           SET status='paused', pause_requested=FALSE, started_at=NULL,
                               acct_wait_since=NULL, error_msg=$11, last_error=$11
                           WHERE status='running' AND pause_requested IS TRUE
                             AND """ + _QUEUE_OBSERVATION_MATCH,
                        *observation, new_msg,
                    )
                    if result != "UPDATE 1":
                        continue
                elif new_status == "pending":
                    result = await pool.execute(
                        """UPDATE operation_queue
                           SET status='pending', error_msg=$11,
                               started_at=NULL,
                               -- Возобновление — новая попытка: накопленное
                               -- ожидание флота к ней не относится, иначе первый
                               -- же занятый флот закроет её словами «не
                               -- дождались за N мин» с чужим N.
                               acct_wait_since=NULL,
                               last_error=$11,
                               retry_count=COALESCE(retry_count, 0)+1,
                               scheduled_for=now() + ($12 * INTERVAL '1 second')
                           WHERE status='running' AND """ + _QUEUE_OBSERVATION_MATCH,
                        *observation, new_msg, backoff_s,
                    )
                    if result != "UPDATE 1":
                        continue
                else:
                    closed = await _dead_letter_op(
                        pool, observation, stuck_min, retry, max_ret)
                    if not closed:
                        continue
                    new_status, new_msg = closed
            except Exception as e:
                log.debug("recovery queue update failed op=%d: %s", op_id, e)
                continue

            action = RecoveryAction(
                recovery_type="queue",
                target_type="operation",
                target_id=op_id,
                action=action_name,
                severity="warning",
                owner_id=owner_id,
                details={
                    "op_type": op["op_type"],
                    "stuck_minutes": stuck_min,
                    "retry_count": retry,
                },
                outcome={"new_status": new_status, "error_msg": new_msg},
                status="success",
            )
            actions.append(action)
            await _log_recovery_event(pool, action)
            log.info(
                "recovery_engine: stuck op #%d (%s, %dmin) → %s",
                op_id,
                op["op_type"],
                stuck_min,
                new_status,
            )
    except Exception as e:
        log.debug("queue_recovery failed owner=%d: %s", owner_id, e)

    return actions


# ─── Operation Recovery ────────────────────────────────────────────────────────


async def _operation_recovery(
    pool: asyncpg.Pool, bot, owner_id: int, *, report_trigger: str = 'auto',
) -> list[RecoveryAction]:
    """Record observations of exhausted attempts; do not retry or send a notice."""
    from services import op_status as _ost_reason

    try:
        async with pool.acquire() as conn:
            async with conn.transaction(isolation="read_committed"):
                # Serialize reports for one owner. The following statement sees
                # the prior committed report (unlike locking inside its snapshot).
                locked = await conn.fetchval(
                    "SELECT pg_try_advisory_xact_lock(hashtextextended($1, 0))",
                    f"infragram:unfinished-recovery-report:{owner_id}",
                )
                if not locked:
                    return []
                entries = await conn.fetch(
                    f"""WITH candidates AS (
                        SELECT oq.id, oq.owner_id, oq.op_type, oq.status, oq.retry_count,
                               jsonb_build_array(oq.retry_count, EXTRACT(EPOCH FROM oq.started_at),
                                                 EXTRACT(EPOCH FROM oq.finished_at)) AS attempt,
                               oq.finished_at
                        FROM operation_queue oq
                        WHERE oq.owner_id=$1
                          AND oq.status IN {_ost_reason.sql_unfinished_list()}
                          AND oq.dead_letter_receipt_due_at IS NULL
                          AND oq.retry_count >= COALESCE(oq.max_retries, 3)
                          AND oq.finished_at > statement_timestamp() - INTERVAL '1 hour'
                          AND oq.finished_at <= statement_timestamp()
                          AND NOT EXISTS (
                              SELECT 1 FROM recovery_events r
                              WHERE r.owner_id=oq.owner_id AND r.target_id=oq.id
                                AND r.recovery_type='operation' AND r.target_type='operation'
                                AND r.action='report_unfinished'
                                AND r.created_at > statement_timestamp() - INTERVAL '3 hours'
                                AND r.details->'attempt' = jsonb_build_array(
                                    oq.retry_count, EXTRACT(EPOCH FROM oq.started_at),
                                    EXTRACT(EPOCH FROM oq.finished_at))
                          )
                        ORDER BY oq.finished_at DESC, oq.id DESC
                        LIMIT 5
                        FOR SHARE OF oq SKIP LOCKED
                    ), recorded AS (
                    INSERT INTO recovery_events (
                        owner_id, recovery_type, target_type, target_id, trigger,
                        action, status, severity, details, outcome, started_at, completed_at
                    )
                    SELECT owner_id, 'operation', 'operation', id, $2,
                           'report_unfinished', 'observed', 'warning',
                           jsonb_build_object('op_type', op_type, 'status', status,
                                              'retry_count', retry_count, 'attempt', attempt),
                           jsonb_build_object('notification', 'not_sent', 'restored', false),
                           statement_timestamp(), statement_timestamp()
                    FROM candidates ORDER BY finished_at DESC, id DESC
                    RETURNING id, target_id, details
                    )
                    SELECT target_id, details FROM recorded ORDER BY id""",
                    owner_id, report_trigger,
                )
    except Exception as e:
        log.debug("operation recovery observation unavailable owner=%d (%s)", owner_id, type(e).__name__)
        if report_trigger == "manual":
            return [RecoveryAction(
                recovery_type="operation", target_type="operation", target_id=None,
                action="report_unavailable", severity="warning", owner_id=owner_id,
                status="failed",
            )]
        return []

    # Return a report only after the durable journal transaction commits.
    return [
        RecoveryAction(
            recovery_type="operation", target_type="operation", target_id=row["target_id"],
            action="report_unfinished", severity="warning", owner_id=owner_id,
            details=json.loads(row["details"]) if isinstance(row["details"], str) else row["details"],
            outcome={"notification": "not_sent", "restored": False}, status="observed",
        )
        for row in entries
    ]


# ─── Запись в БД ──────────────────────────────────────────────────────────────


async def _log_recovery_event(pool: asyncpg.Pool, action: RecoveryAction) -> int | None:
    """Записать действие по восстановлению в recovery_events."""
    try:

        row = await pool.fetchrow(
            """INSERT INTO recovery_events
               (owner_id, recovery_type, target_type, target_id, trigger,
                action, status, severity, details, outcome, started_at, completed_at)
               VALUES ($1,$2,$3,$4,'auto',$5,$6,$7,$8,$9,NOW(),NOW())
               RETURNING id""",
            action.owner_id,
            action.recovery_type,
            action.target_type,
            action.target_id,
            action.action,
            action.status,
            action.severity,
            json.dumps(action.details),
            json.dumps(action.outcome),
        )
        return row["id"] if row else None
    except Exception as e:
        log.debug("_log_recovery_event failed: %s", e)
        return None


async def log_manual_recovery(
    pool: asyncpg.Pool,
    owner_id: int,
    recovery_type: str,
    target_type: str,
    target_id: int | None,
    action: str,
    severity: str,
    details: dict,
    outcome: dict,
    status: str = "success",
) -> int | None:
    """Записать ручное действие по восстановлению (из UI)."""

    try:
        row = await pool.fetchrow(
            """INSERT INTO recovery_events
               (owner_id, recovery_type, target_type, target_id, trigger,
                action, status, severity, details, outcome, started_at, completed_at)
               VALUES ($1,$2,$3,$4,'manual',$5,$6,$7,$8,$9,NOW(),NOW())
               RETURNING id""",
            owner_id,
            recovery_type,
            target_type,
            target_id,
            action,
            status,
            severity,
            json.dumps(details),
            json.dumps(outcome),
        )
        return row["id"] if row else None
    except Exception as e:
        log.debug("log_manual_recovery failed: %s", e)
        return None


# ─── Snapshot здоровья системы ────────────────────────────────────────────────


async def take_health_snapshot(pool: asyncpg.Pool, owner_id: int) -> int:
    """Сделать снапшот состояния системы и вернуть health_score 0-100."""
    try:

        acc_row = await pool.fetchrow(
            """SELECT
                   COUNT(*) FILTER (WHERE is_active) AS total,
                   COUNT(*) FILTER (WHERE is_active AND (cooldown_until IS NULL OR cooldown_until < NOW())) AS ready,
                   COUNT(*) FILTER (WHERE is_active AND cooldown_until > NOW()) AS in_cooldown,
                   AVG(COALESCE(trust_score, 1.0)) FILTER (WHERE is_active) AS avg_trust
               FROM tg_accounts WHERE owner_id=$1""",
            owner_id,
        )
        total_acc = acc_row["total"] or 0
        ready_acc = acc_row["ready"] or 0
        in_cooldown = acc_row["in_cooldown"] or 0
        avg_trust = float(acc_row["avg_trust"] or 0.7)

        ops_row = await pool.fetchrow(
            """SELECT
                   COUNT(*) FILTER (WHERE status='pending') AS pending,
                   COUNT(*) FILTER (WHERE status='running') AS running,
                   COUNT(*) FILTER (WHERE status='failed' AND created_at > NOW()-INTERVAL '24h') AS failed_24h,
                   COUNT(*) FILTER (WHERE status='done' AND created_at > NOW()-INTERVAL '24h') AS done_24h
               FROM operation_queue WHERE owner_id=$1""",
            owner_id,
        )
        ops_pending = ops_row["pending"] or 0
        ops_running = ops_row["running"] or 0
        ops_failed_24h = ops_row["failed_24h"] or 0
        ops_done_24h = ops_row["done_24h"] or 0

        proxy_row = await pool.fetchrow(
            """SELECT
                   COUNT(*) AS total,
                   COUNT(*) FILTER (WHERE is_active) AS active
               FROM user_proxies WHERE owner_id=$1""",
            owner_id,
        )
        proxies_total = proxy_row["total"] or 0
        proxies_healthy = proxy_row["active"] or 0

        alerts_row = await pool.fetchrow(
            "SELECT COUNT(*) AS cnt FROM infrastructure_alerts WHERE owner_id=$1 AND is_active=TRUE",
            owner_id,
        )
        anomalies_row = await pool.fetchrow(
            "SELECT COUNT(*) AS cnt FROM anomaly_events WHERE owner_id=$1 AND is_active=TRUE",
            owner_id,
        )
        recoveries_row = await pool.fetchrow(
            "SELECT COUNT(*) AS cnt FROM recovery_events WHERE owner_id=$1 AND status='running'",
            owner_id,
        )

        active_alerts = (alerts_row["cnt"] if alerts_row else 0) or 0
        active_anomalies = (anomalies_row["cnt"] if anomalies_row else 0) or 0
        active_recoveries = (recoveries_row["cnt"] if recoveries_row else 0) or 0

        # ─── Вычислить health_score ────────────────────────────────────────
        score = 100

        # Аккаунты (0-35 очков)
        if total_acc == 0:
            acc_score = 0
        elif ready_acc == 0:
            acc_score = 5
        elif ready_acc == 1:
            acc_score = 15
        else:
            readiness_ratio = ready_acc / total_acc
            acc_score = int(35 * min(readiness_ratio * 1.2, 1.0))
        score = score - (35 - acc_score)

        # Trust (0-25 очков)
        trust_score = int(25 * avg_trust)
        score = score - (25 - trust_score)

        # Операции (0-20 очков)
        total_ops = ops_failed_24h + ops_done_24h
        if total_ops > 0:
            fail_rate = ops_failed_24h / total_ops
            ops_score = int(20 * (1 - fail_rate))
        else:
            ops_score = 20
        if ops_pending > 20:
            ops_score = max(0, ops_score - 5)
        score = score - (20 - ops_score)

        # Активные алерты / аномалии (0-20 очков)
        alert_penalty = min(20, active_alerts * 5 + active_anomalies * 3)
        score = max(0, score - alert_penalty)

        health_score = max(0, min(100, score))

        components = {
            "accounts": acc_score,
            "trust": trust_score,
            "operations": ops_score,
            "alerts": max(0, 20 - alert_penalty),
        }

        await pool.execute(
            """INSERT INTO system_health_snapshots
               (owner_id, health_score, accounts_ready, accounts_total, accounts_in_cooldown,
                avg_trust_score, ops_pending, ops_running, ops_failed_24h, ops_done_24h,
                proxies_healthy, proxies_total, active_alerts, active_anomalies,
                active_recoveries, components)
               VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16)""",
            owner_id,
            health_score,
            ready_acc,
            total_acc,
            in_cooldown,
            avg_trust,
            ops_pending,
            ops_running,
            ops_failed_24h,
            ops_done_24h,
            proxies_healthy,
            proxies_total,
            active_alerts,
            active_anomalies,
            active_recoveries,
            json.dumps(components),
        )
        return health_score

    except Exception as e:
        log.debug("take_health_snapshot failed owner=%d: %s", owner_id, e)
        return 0


async def get_current_health(pool: asyncpg.Pool, owner_id: int) -> dict:
    """Получить последний снапшот здоровья системы (из БД или вычислить)."""
    try:
        row = await pool.fetchrow(
            """SELECT * FROM system_health_snapshots
               WHERE owner_id=$1
               ORDER BY snapshot_at DESC LIMIT 1""",
            owner_id,
        )
        if row and row["snapshot_at"]:
            import datetime

            age = (
                datetime.datetime.now(datetime.timezone.utc) - row["snapshot_at"]
            ).total_seconds()
            if age < 3600:  # если снапшот свежее 1ч — вернуть его
                return dict(row)
    except Exception as e:
        log.debug("get_current_health db read failed: %s", e)

    # Вычислить свежий снапшот
    score = await take_health_snapshot(pool, owner_id)
    return {"health_score": score}


async def get_recent_recovery_events(
    pool: asyncpg.Pool,
    owner_id: int,
    limit: int = 20,
) -> list[dict]:
    """Получить последние события восстановления."""
    try:
        rows = await pool.fetch(
            """SELECT id, recovery_type, target_type, target_id, trigger,
                      action, status, severity, details, outcome, created_at
               FROM recovery_events
               WHERE owner_id=$1
               ORDER BY created_at DESC
               LIMIT $2""",
            owner_id,
            limit,
        )
        return [dict(r) for r in rows]
    except Exception as e:
        log.debug("get_recent_recovery_events failed: %s", e)
        return []


# ─── Фоновый цикл ─────────────────────────────────────────────────────────────


async def run_recovery_loop(pool: asyncpg.Pool, bot) -> None:
    """Фоновый цикл: каждые 15 минут запускает полный цикл восстановления."""
    log.info("recovery_engine: loop started (interval=15min)")
    await asyncio.sleep(120)  # 2-минутная задержка после старта

    while True:
        try:
            actions = await run_full_recovery(pool, bot)
            if actions:
                success = [a for a in actions if a.status == "success"]
                log.info(
                    "recovery_engine: cycle complete — %d actions (%d successful)",
                    len(actions),
                    len(success),
                )

            # Снапшоты здоровья для всех владельцев
            try:
                owner_rows = await pool.fetch(
                    "SELECT DISTINCT owner_id FROM tg_accounts WHERE is_active=TRUE"
                )
                for row in owner_rows:
                    try:
                        await take_health_snapshot(pool, row["owner_id"])
                    except Exception as e:
                        log_exc_swallow(log, "run_recovery_loop: take_health_snapshot")
            except Exception as e:
                log.debug("recovery_engine snapshot cycle: %s", e)

        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("recovery_engine loop error: %s", e, exc_info=True)

        await asyncio.sleep(_RECOVERY_INTERVAL)
