"""
Infrastructure Memory — системная память о производительности ресурсов.

Отслеживает в реальном времени:
  - Какие аккаунты успешно выполняли какие операции
  - Паттерны ошибок по аккаунтам/прокси/типам операций
  - Паттерны времени суток (когда операции успешнее)
  - Качество прокси по типам операций

Хранит состояние in-memory (как flood_engine) + персистирует в БД через schema_v65.
Интегрируется с resource_selector для принятия умных решений о выборе ресурсов.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Optional

import asyncpg
from services.logger import log_exc_swallow

from services import account_status as _acc_status_mod

log = logging.getLogger(__name__)

# ── In-memory хранилище ───────────────────────────────────────────────────────


@dataclass
class _AccountActionRecord:
    """История операций одного аккаунта по одному типу действия."""

    account_id: int
    action_type: str
    successes: int = 0
    failures: int = 0
    last_success_at: float = 0.0
    last_failure_at: float = 0.0
    last_errors: list[str] = field(default_factory=list)  # последние 5 ошибок
    hour_successes: dict[int, int] = field(default_factory=dict)  # час → число успехов
    avg_duration_s: float = (
        0.0  # скользящее среднее времени выполнения (сек на элемент)
    )
    duration_samples: int = 0  # количество измерений duration
    # Сколько успехов/провалов уже УЛЕТЕЛО в БД. Нужно, чтобы флашить ПРИРОСТ,
    # а не абсолют: при двух репликах перезапись абсолютом («successes =
    # EXCLUDED.successes») затирает инкременты соседа. В том же запросе метки
    # времени сливались через GREATEST — счётчики были единственным местом,
    # где слияния не было.
    flushed_successes: int = 0
    flushed_failures: int = 0

    @property
    def total(self) -> int:
        return self.successes + self.failures

    @property
    def success_rate(self) -> float:
        if self.total == 0:
            return 0.5  # нейтральный по умолчанию
        return self.successes / self.total

    @property
    def memory_score(self) -> float:
        """Score от 0 (плохой) до 1 (отличный) на основе истории."""
        rate = self.success_rate
        # Вес опыта: чем больше операций, тем точнее оценка
        confidence = min(1.0, self.total / 20.0)
        # Смещение к 0.5 при малом опыте (shrinkage к нейтральному)
        return rate * confidence + 0.5 * (1 - confidence)


@dataclass
class _ProxyRecord:
    """История качества прокси по типам операций."""

    proxy_url: str
    action_type: str
    successes: int = 0
    failures: int = 0
    avg_latency_ms: float = 0.0
    last_success_at: float = 0.0
    last_failure_at: float = 0.0
    flushed_successes: int = 0      # см. одноимённые поля у _AccountActionRecord
    flushed_failures: int = 0

    @property
    def success_rate(self) -> float:
        total = self.successes + self.failures
        return self.successes / total if total > 0 else 0.5


# Global in-memory state
# (account_id, action_type) -> _AccountActionRecord
_account_memory: dict[tuple[int, str], _AccountActionRecord] = {}

# (proxy_url, action_type) -> _ProxyRecord
_proxy_memory: dict[tuple[str, str], _ProxyRecord] = {}

# Dirty set для отложенной записи в БД
_dirty_account_keys: set[tuple[int, str]] = set()
_dirty_proxy_keys: set[tuple[str, str]] = set()

# Фоновая задача для записи в БД
_flush_task: Optional[asyncio.Task] = None
_FLUSH_INTERVAL = 60  # секунд между записью в БД
_PROXY_FP_RE = re.compile(r"^[0-9a-f]{64}$")


def _proxy_identity(proxy_url: str) -> str:
    """Необратимый стабильный ключ прокси без credentials в памяти и БД."""
    value = str(proxy_url or "").strip()
    if not value:
        return ""
    if _PROXY_FP_RE.fullmatch(value):
        return value
    from services.token_vault import proxy_fingerprint

    return proxy_fingerprint(value)


# ── Запись событий ────────────────────────────────────────────────────────────


def record_account_op(
    account_id: int,
    action_type: str,
    success: bool,
    error: Optional[str] = None,
    duration_s: Optional[float] = None,
) -> None:
    """Записать результат операции для аккаунта (in-memory, non-blocking).

    duration_s — время выполнения одного элемента в секундах (для обучения Prediction Engine).
    Вызывается из account_manager, strike_engine, op_worker после каждой операции.
    """
    key = (account_id, action_type)
    if key not in _account_memory:
        _account_memory[key] = _AccountActionRecord(
            account_id=account_id, action_type=action_type
        )
    rec = _account_memory[key]
    now = time.time()

    if success:
        rec.successes += 1
        rec.last_success_at = now
        # Трекинг по часу суток
        hour = int(time.strftime("%H", time.localtime(now)))
        rec.hour_successes[hour] = rec.hour_successes.get(hour, 0) + 1
        # Скользящее среднее времени выполнения (только успешные)
        if duration_s is not None and duration_s > 0:
            n = rec.duration_samples + 1
            rec.avg_duration_s = rec.avg_duration_s * (n - 1) / n + duration_s / n
            rec.duration_samples = n
    else:
        rec.failures += 1
        rec.last_failure_at = now
        if error:
            # Хранить последние 5 ошибок
            rec.last_errors = (rec.last_errors + [error[:100]])[-5:]

    _dirty_account_keys.add(key)


def record_proxy_op(
    proxy_url: str,
    action_type: str,
    success: bool,
    latency_ms: float = 0.0,
) -> None:
    """Записать результат операции для прокси (in-memory, non-blocking).

    Ключ нормализуется к необратимому fingerprint: proxy_url может прийти
    зашифрованным из user_proxies, но credentials не должны попадать в
    process-global память и таблицу статистики.
    """
    if not proxy_url:
        return
    proxy_ref = _proxy_identity(proxy_url)
    key = (proxy_ref, action_type)
    if key not in _proxy_memory:
        _proxy_memory[key] = _ProxyRecord(proxy_url=proxy_ref, action_type=action_type)
    rec = _proxy_memory[key]
    now = time.time()

    if success:
        rec.successes += 1
        rec.last_success_at = now
        if latency_ms > 0:
            # Скользящее среднее задержки
            n = rec.successes
            rec.avg_latency_ms = rec.avg_latency_ms * (n - 1) / n + latency_ms / n
    else:
        rec.failures += 1
        rec.last_failure_at = now

    _dirty_proxy_keys.add(key)


# ── Запросы памяти ────────────────────────────────────────────────────────────


def get_account_score(account_id: int, action_type: str) -> float:
    """Получить memory_score аккаунта для данного типа действия.

    Возвращает float от 0 до 1 (0.5 = нейтральный/новый).
    """
    key = (account_id, action_type)
    if key not in _account_memory:
        # Также проверить "default" action_type как fallback
        key_default = (account_id, "default")
        if key_default in _account_memory:
            return _account_memory[key_default].memory_score
        return 0.5  # нейтральный
    return _account_memory[key].memory_score


def get_proxy_score(proxy_url: str, action_type: str) -> float:
    """Получить success_rate прокси для данного типа действия.

    Ключ нормализуется к fingerprint (симметрично record_proxy_op).
    """
    if not proxy_url:
        return 0.5
    key = (_proxy_identity(proxy_url), action_type)
    if key not in _proxy_memory:
        return 0.5
    return _proxy_memory[key].success_rate


def get_proxy_summary(proxy_url: str) -> Optional[dict]:
    """Сводная статистика прокси по всем типам действий (реальные операции).

    Возвращает {success, fail, total, success_rate, avg_latency_ms, last_check}
    или None, если по прокси ещё нет наблюдений. Используется админ-панелью,
    чтобы показывать РЕАЛЬНОЕ качество прокси, а не только результаты test_proxy.

    Ключ нормализуется к fingerprint (симметрично record_proxy_op/get_proxy_score).
    """
    if not proxy_url:
        return None
    proxy_ref = _proxy_identity(proxy_url)
    recs = [r for (ref, _), r in _proxy_memory.items() if ref == proxy_ref]
    if not recs:
        return None
    success = sum(r.successes for r in recs)
    fail = sum(r.failures for r in recs)
    total = success + fail
    if total == 0:
        return None
    lat_recs = [r for r in recs if r.avg_latency_ms > 0 and r.successes > 0]
    avg_latency = (
        int(sum(r.avg_latency_ms * r.successes for r in lat_recs)
            / sum(r.successes for r in lat_recs))
        if lat_recs else 0
    )
    last_check = max(
        (max(r.last_success_at, r.last_failure_at) for r in recs), default=0.0
    )
    return {
        "success": success,
        "fail": fail,
        "total": total,
        "success_rate": round(success / total * 100, 1),
        "avg_latency_ms": avg_latency,
        "last_check": last_check,
    }


def get_account_avg_duration(account_id: int, action_type: str) -> Optional[float]:
    """Вернуть среднее время выполнения одного элемента (сек), или None если нет данных.

    Используется Prediction Engine для обучения на реальных временах вместо статичных констант.
    """
    key = (account_id, action_type)
    if key not in _account_memory:
        return None
    rec = _account_memory[key]
    if rec.duration_samples < 3:
        return None  # недостаточно данных
    return rec.avg_duration_s


def get_best_hour(account_id: int, action_type: str) -> Optional[int]:
    """Вернуть час суток с наибольшим числом успехов для аккаунта, или None."""
    key = (account_id, action_type)
    if key not in _account_memory:
        return None
    hrs = _account_memory[key].hour_successes
    if not hrs:
        return None
    return max(hrs, key=hrs.__getitem__)


def get_account_summary(account_id: int, action_type: str = "default") -> dict:
    """Получить сводку по аккаунту для данного action_type."""
    key = (account_id, action_type)
    if key not in _account_memory:
        return {
            "account_id": account_id,
            "action_type": action_type,
            "total": 0,
            "successes": 0,
            "failures": 0,
            "success_rate": 0.5,
            "memory_score": 0.5,
            "last_errors": [],
            "best_hour": None,
        }
    rec = _account_memory[key]
    return {
        "account_id": account_id,
        "action_type": action_type,
        "total": rec.total,
        "successes": rec.successes,
        "failures": rec.failures,
        "success_rate": round(rec.success_rate, 3),
        "memory_score": round(rec.memory_score, 3),
        "last_errors": rec.last_errors,
        "best_hour": get_best_hour(account_id, action_type),
    }


def rank_accounts_by_memory(
    account_ids: list[int],
    action_type: str,
) -> list[tuple[int, float]]:
    """Отсортировать аккаунты по memory_score для данного action_type.

    Возвращает list of (account_id, memory_score), убывающий порядок.
    """
    scored = [
        (acc_id, get_account_score(acc_id, action_type)) for acc_id in account_ids
    ]
    return sorted(scored, key=lambda x: x[1], reverse=True)


def get_error_patterns(account_id: int) -> dict[str, list[str]]:
    """Получить паттерны ошибок аккаунта по всем типам операций."""
    result = {}
    for (acc_id, action_type), rec in _account_memory.items():
        if acc_id == account_id and rec.last_errors:
            result[action_type] = rec.last_errors
    return result


# ── Персистентность в БД ──────────────────────────────────────────────────────


_ACCOUNT_UPSERT = """INSERT INTO infra_memory_accounts
       (account_id, action_type, successes, failures,
        last_success_at, last_failure_at, last_errors,
        avg_duration_s, updated_at)
   VALUES ($1, $2, $3, $4,
       to_timestamp($5), to_timestamp($6),
       $7, $8, NOW())
   ON CONFLICT (account_id, action_type)
   DO UPDATE SET
       -- ПРИБАВЛЯЕМ прирост, а не перезаписываем абсолютом:
       -- иначе вторая реплика затирает инкременты первой.
       -- $3/$4 здесь — дельта с прошлого флаша.
       successes = infra_memory_accounts.successes + EXCLUDED.successes,
       failures = infra_memory_accounts.failures + EXCLUDED.failures,
       last_success_at = GREATEST(infra_memory_accounts.last_success_at, EXCLUDED.last_success_at),
       last_failure_at = GREATEST(infra_memory_accounts.last_failure_at, EXCLUDED.last_failure_at),
       last_errors = EXCLUDED.last_errors,
       avg_duration_s = CASE
           WHEN EXCLUDED.avg_duration_s > 0 THEN EXCLUDED.avg_duration_s
           ELSE infra_memory_accounts.avg_duration_s
       END,
       updated_at = NOW()"""

_PROXY_UPSERT = """INSERT INTO infra_memory_proxies
       (proxy_url, action_type, successes, failures,
        avg_latency_ms, last_success_at, last_failure_at, updated_at)
   VALUES ($1, $2, $3, $4, $5,
       to_timestamp($6), to_timestamp($7), NOW())
   ON CONFLICT (proxy_url, action_type)
   DO UPDATE SET
       -- Прирост, а не абсолют (см. infra_memory_accounts).
       successes = infra_memory_proxies.successes + EXCLUDED.successes,
       failures = infra_memory_proxies.failures + EXCLUDED.failures,
       avg_latency_ms = EXCLUDED.avg_latency_ms,
       last_success_at = GREATEST(infra_memory_proxies.last_success_at, EXCLUDED.last_success_at),
       last_failure_at = GREATEST(infra_memory_proxies.last_failure_at, EXCLUDED.last_failure_at),
       updated_at = NOW()"""

_FLUSH_CHUNK = 500


async def _flush_batch(pool, sql, batch, dirty, label) -> None:
    """Записать пачку; запись, которая не легла, остаётся dirty целиком.

    Кусок идёт одним executemany (атомарно). Упал кусок — его записи пробуются
    поштучно, чтобы одна битая запись не держала в долгу весь флот.
    """
    for i in range(0, len(batch), _FLUSH_CHUNK):
        chunk = batch[i:i + _FLUSH_CHUNK]
        try:
            await pool.executemany(sql, [args for *_, args in chunk])
            done = chunk
        except Exception as e:
            log.warning("infra_memory flush batch of %d failed, retrying one by one: %s",
                        len(chunk), type(e).__name__)
            done = []
            for item in chunk:
                try:
                    await pool.execute(sql, *item[-1])
                    done.append(item)
                except Exception as e1:
                    log.warning("infra_memory flush %s: %s", label(item[0]), type(e1).__name__)
                    # Отметку НЕ двигаем: при повторе прирост уйдёт целиком.
                    dirty.add(item[0])
        for _key, rec, succ, fail, _args in done:
            # Прирост записан — фиксируем отметку на снятом значении. БЕЗ этого
            # следующий флаш прибавил бы те же значения ещё раз.
            rec.flushed_successes = succ
            rec.flushed_failures = fail


async def flush_to_db(pool: asyncpg.Pool) -> None:
    """Записать dirty-записи в БД. Вызывается фоновой задачей каждые 60 секунд."""
    # Одна пачка на таблицу (executemany атомарен), а не запрос на запись:
    # на широком флоте за минуту набегают тысячи пар «аккаунт × действие», и
    # поштучный флаш держал соединение пула всё это время. Отметки «записано»
    # двигаются на СНЯТЫЕ до записи значения: прирост, пришедший во время
    # await, остаётся долгом следующего флаша, а не теряется.
    dirty_accounts = sorted(_dirty_account_keys, key=lambda k: (k[0], k[1]))
    _dirty_account_keys.clear()
    acc_batch = []
    for key in dirty_accounts:
        rec = _account_memory.get(key)
        if not rec:
            continue
        acc_batch.append((key, rec, rec.successes, rec.failures, (
            rec.account_id,
            rec.action_type,
            max(0, rec.successes - rec.flushed_successes),
            max(0, rec.failures - rec.flushed_failures),
            rec.last_success_at if rec.last_success_at > 0 else None,
            rec.last_failure_at if rec.last_failure_at > 0 else None,
            list(rec.last_errors),
            rec.avg_duration_s if rec.avg_duration_s > 0 else 0.0,
        )))
    await _flush_batch(pool, _ACCOUNT_UPSERT, acc_batch, _dirty_account_keys,
                       lambda key: f"account {key[0]}/{key[1]}")

    dirty_proxies = sorted(_dirty_proxy_keys, key=lambda k: (k[0], k[1]))
    _dirty_proxy_keys.clear()
    proxy_batch = []
    for key in dirty_proxies:
        rec = _proxy_memory.get(key)
        if not rec:
            continue
        proxy_batch.append((key, rec, rec.successes, rec.failures, (
            rec.proxy_url,
            rec.action_type,
            max(0, rec.successes - rec.flushed_successes),
            max(0, rec.failures - rec.flushed_failures),
            rec.avg_latency_ms,
            rec.last_success_at if rec.last_success_at > 0 else None,
            rec.last_failure_at if rec.last_failure_at > 0 else None,
        )))
    await _flush_batch(pool, _PROXY_UPSERT, proxy_batch, _dirty_proxy_keys,
                       lambda key: f"proxy fingerprint={key[0][:12]} action={key[1]}")

    if dirty_accounts or dirty_proxies:
        log.debug(
            "infra_memory flush: %d account records, %d proxy records",
            len(dirty_accounts),
            len(dirty_proxies),
        )


async def load_from_db(pool: asyncpg.Pool, owner_id: int) -> None:
    """Загрузить историю из БД при старте (для восстановления после рестарта).

    Загружает только активные аккаунты владельца, не перезаписывает in-memory данные
    если они уже накоплены.
    """
    try:
        rows = await pool.fetch(
            """SELECT ima.account_id, ima.action_type,
                      ima.successes, ima.failures,
                      EXTRACT(EPOCH FROM ima.last_success_at) as last_success_ts,
                      EXTRACT(EPOCH FROM ima.last_failure_at) as last_failure_ts,
                      ima.last_errors,
                      COALESCE(ima.avg_duration_s, 0) AS avg_duration_s
               FROM infra_memory_accounts ima
               JOIN tg_accounts a ON a.id = ima.account_id
               WHERE a.owner_id = $1 AND a.is_active = TRUE""",
            owner_id,
        )
        loaded = 0
        for row in rows:
            key = (row["account_id"], row["action_type"])
            if key in _account_memory:
                # Не перетирать свежие in-memory данные устаревшими из БД
                continue
            successes = row["successes"] or 0
            failures = row["failures"] or 0
            avg_dur = float(row["avg_duration_s"] or 0)
            rec = _AccountActionRecord(
                account_id=row["account_id"],
                action_type=row["action_type"],
                successes=successes,
                failures=failures,
                last_success_at=float(row["last_success_ts"] or 0),
                last_failure_at=float(row["last_failure_ts"] or 0),
                last_errors=list(row["last_errors"] or []),
                avg_duration_s=avg_dur,
                # duration только для успешных; если avg есть — инициализируем как successes
                duration_samples=successes if avg_dur > 0 else 0,
                # Загруженное из БД уже ТАМ записано. Без этой отметки первый же
                # флаш прибавил бы весь абсолют поверх — счётчики бы удвоились.
                flushed_successes=successes,
                flushed_failures=failures,
            )
            _account_memory[key] = rec
            loaded += 1

        log.info(
            "infra_memory: loaded %d account records for owner=%d", loaded, owner_id
        )
    except Exception as e:
        log.warning("infra_memory load_from_db failed for owner=%d: %s", owner_id, e)


async def load_all_from_db(pool: asyncpg.Pool) -> None:
    """Загрузить всю историю из БД при старте без фильтрации по owner_id.

    Вызывается один раз из run_flush_loop перед первым sleep,
    чтобы восстановить learned patterns после рестарта бота.
    Не перезаписывает уже накопленные in-memory данные.
    """
    # --- аккаунты ---
    try:
        rows = await pool.fetch(
            """SELECT account_id, action_type,
                      successes, failures,
                      EXTRACT(EPOCH FROM last_success_at) as last_success_ts,
                      EXTRACT(EPOCH FROM last_failure_at) as last_failure_ts,
                      last_errors,
                      COALESCE(avg_duration_s, 0) AS avg_duration_s
               FROM infra_memory_accounts
               WHERE successes + failures > 0"""
        )
        loaded = 0
        for row in rows:
            key = (row["account_id"], row["action_type"])
            if key in _account_memory:
                continue  # не перетирать свежие in-memory данные
            successes = row["successes"] or 0
            avg_dur = float(row["avg_duration_s"] or 0)
            rec = _AccountActionRecord(
                account_id=row["account_id"],
                action_type=row["action_type"],
                successes=successes,
                failures=row["failures"] or 0,
                last_success_at=float(row["last_success_ts"] or 0),
                last_failure_at=float(row["last_failure_ts"] or 0),
                last_errors=list(row["last_errors"] or []),
                avg_duration_s=avg_dur,
                duration_samples=successes if avg_dur > 0 else 0,
                # Загруженное уже в БД — без отметки первый флаш прибавил бы
                # абсолют поверх себя и счётчики удвоились бы на каждом рестарте.
                flushed_successes=successes,
                flushed_failures=row["failures"] or 0,
            )
            _account_memory[key] = rec
            loaded += 1
        log.info("infra_memory: loaded %d account records from DB on startup", loaded)
    except Exception as e:
        # Таблица может не существовать до первой миграции — это нормально
        log.info("infra_memory: load_all_from_db accounts skipped (%s)", type(e).__name__)

    # --- прокси ---
    try:
        proxy_query = (
            """SELECT proxy_url, action_type,
                      successes, failures,
                      avg_latency_ms,
                      EXTRACT(EPOCH FROM last_success_at) as last_success_ts,
                      EXTRACT(EPOCH FROM last_failure_at) as last_failure_ts
               FROM infra_memory_proxies
               WHERE successes + failures > 0"""
        )
        proxy_rows = await pool.fetch(proxy_query)
        legacy_rows = [row for row in proxy_rows
                       if not _PROXY_FP_RE.fullmatch(str(row["proxy_url"] or ""))]
        for row in legacy_rows:
            # Один SQL атомарно переносит старую plaintext-строку в fingerprint,
            # сливая её с уже существующей статистикой при повторном запуске.
            await pool.execute(
                """WITH moved AS (
                       DELETE FROM infra_memory_proxies
                       WHERE proxy_url=$1 AND action_type=$2
                       RETURNING action_type,successes,failures,avg_latency_ms,
                                 last_success_at,last_failure_at,updated_at
                   )
                   INSERT INTO infra_memory_proxies
                       (proxy_url,action_type,successes,failures,avg_latency_ms,
                        last_success_at,last_failure_at,updated_at)
                   SELECT $3,action_type,successes,failures,avg_latency_ms,
                          last_success_at,last_failure_at,updated_at FROM moved
                   ON CONFLICT(proxy_url,action_type) DO UPDATE SET
                       successes=infra_memory_proxies.successes+EXCLUDED.successes,
                       failures=infra_memory_proxies.failures+EXCLUDED.failures,
                       avg_latency_ms=GREATEST(infra_memory_proxies.avg_latency_ms,
                                              EXCLUDED.avg_latency_ms),
                       last_success_at=GREATEST(infra_memory_proxies.last_success_at,
                                                EXCLUDED.last_success_at),
                       last_failure_at=GREATEST(infra_memory_proxies.last_failure_at,
                                                EXCLUDED.last_failure_at),
                       updated_at=GREATEST(infra_memory_proxies.updated_at,
                                           EXCLUDED.updated_at)""",
                row["proxy_url"], row["action_type"], _proxy_identity(row["proxy_url"]),
            )
        if legacy_rows:
            proxy_rows = await pool.fetch(proxy_query)
        loaded_proxies = 0
        for row in proxy_rows:
            proxy_ref = _proxy_identity(row["proxy_url"])
            key = (proxy_ref, row["action_type"])
            if key in _proxy_memory:
                continue  # не перетирать свежие in-memory данные
            rec = _ProxyRecord(
                proxy_url=proxy_ref,
                action_type=row["action_type"],
                successes=row["successes"] or 0,
                failures=row["failures"] or 0,
                avg_latency_ms=float(row["avg_latency_ms"] or 0),
                last_success_at=float(row["last_success_ts"] or 0),
                last_failure_at=float(row["last_failure_ts"] or 0),
                # Загруженное уже в БД — иначе первый флаш удвоит счётчики.
                flushed_successes=row["successes"] or 0,
                flushed_failures=row["failures"] or 0,
            )
            _proxy_memory[key] = rec
            loaded_proxies += 1
        if loaded_proxies:
            log.info(
                "infra_memory: loaded %d proxy records from DB on startup", loaded_proxies
            )
    except Exception as e:
        log.info("infra_memory: load_all_from_db proxies skipped (%s)", type(e).__name__)


async def run_flush_loop(pool: asyncpg.Pool) -> None:
    """Фоновый цикл: загружает историю при старте, затем периодически пишет dirty-данные в БД."""
    log.info("infra_memory: flush loop started (interval=%ds)", _FLUSH_INTERVAL)
    # Один раз — загрузить всё при старте
    await load_all_from_db(pool)
    while True:
        try:
            await asyncio.sleep(_FLUSH_INTERVAL)
            if _dirty_account_keys or _dirty_proxy_keys:
                await flush_to_db(pool)
        except asyncio.CancelledError:
            # Финальный flush перед остановкой
            try:
                await flush_to_db(pool)
            except Exception as e:
                log_exc_swallow(log, "run_flush_loop: flush_to_db")
            raise
        except Exception as e:
            log.warning("infra_memory flush loop error: %s", e)


# ── Отчёты ────────────────────────────────────────────────────────────────────


def format_account_report(account_ids: list[int], action_type: str) -> str:
    """Форматированный отчёт о памяти аккаунтов для Telegram."""
    if not account_ids:
        return "Нет данных"

    ranked = rank_accounts_by_memory(account_ids, action_type)
    lines = [f"📊 <b>Infrastructure Memory</b> [{action_type}]\n"]

    for acc_id, score in ranked[:10]:
        key = (acc_id, action_type)
        if key in _account_memory:
            rec = _account_memory[key]
            bar = "█" * round(score * 5) + "░" * (5 - round(score * 5))
            lines.append(
                f"acc:{acc_id} [{bar}] {score:.0%} ({rec.successes}✅/{rec.failures}❌)"
            )
        else:
            lines.append(f"acc:{acc_id} [░░░░░] нет данных")

    return "\n".join(lines)


# ── Единый риск-пульс аккаунта (Волна S/1B: кровоток иммунных сигналов) ────────
# Сводит РАЗРОЗНЕННЫЕ иммунные сигналы (restriction_events, account_flood_log)
# в один «пульс», который читают нервная (op_worker) и кровеносная (account_manager)
# системы ПЕРЕД действием. Продюсеры не меняются — агрегируем на чтении поверх
# уже существующих таблиц. Всё DB-based (в отличие от in-memory кэша выше).

async def record_account_restriction(
        pool, owner_id: int, account_id: int, event_type: str, *,
        severity: str = "critical", details: dict | None = None,
        dedup_minutes: int = 60) -> bool:
    """Записать ограничение аккаунта в `restriction_events` — ЕДИНЫЙ вход сигнала.

    ЗАЧЕМ ОТДЕЛЬНАЯ ФУНКЦИЯ, И ПОЧЕМУ ЗДЕСЬ. Эту таблицу читают четыре
    предохранителя продукта: гейт операций `is_account_quarantined` (ниже),
    риск-пульс `get_account_health` (ниже), `anti_storm` (волна банов →
    глубокий сон флота) и мониторинг. А писали в неё только два детектора:
    `shadowban_monitor` (падение позиции бота и высокий флуд) и
    `drift_detector` (переименование канала). СОБСТВЕННЫЕ находки бана
    продукта — `acc_status='banned'` от исполнителя операций и от прогрева —
    в таблицу не попадали вообще.

    Что из этого следовало. `anti_storm` объявляет шторм по числу РАЗНЫХ
    аккаунтов с критическим ограничением за 30 минут, считая их по этой
    таблице, и зовётся ровно из хука бана. Telegram выкашивал двадцать
    аккаунтов за десять минут, хук срабатывал двадцать раз — и каждый раз
    видел ноль: предохранитель против волны банов не мог сработать на бане
    никогда. Гейт операций по той же причине не знал о банах, найденных самим
    продуктом, и аккаунт не брался в работу только потому, что его отсеивали
    отдельные фильтры `acc_status` в запросах выборки.

    Производитель сигнала живёт рядом с его читателями, чтобы следующий
    детектор бана писал туда же, а не в свою таблицу.

    `dedup_minutes` — не писать второе такое же событие по тому же аккаунту
    внутри окна: хук бана дёргается на каждой операции, которая налетела на
    этот аккаунт, а шторм считает РАЗНЫЕ аккаунты, так что на его решение
    дедуп не влияет. 0 — писать всегда.

    Fail-open: вернуть False, но не ронять вызывающего. Сигнал важен, но
    операция, которая уже наткнулась на бан, не должна падать из-за записи.

    ЗАТО С ПОВТОРОМ И ГРОМКО. Это ЕДИНСТВЕННЫЙ вход сигнала, и потерянная
    запись — не неполный отчёт, а выключенный предохранитель: аккаунт не уйдёт
    в карантин (гейт операций возьмёт его в следующую же работу), а `anti_storm`
    не посчитает его в волне банов — то есть ровно тот разрыв, ради закрытия
    которого функция и появилась, только для одного аккаунта. Блип к базе
    лечится повтором, и он здесь ничего не стоит: запись идёт из хука бана, а
    не по каждой цели. Не записали и со второго раза — `error` с прямой
    формулировкой, как у журнала целей: предохранитель, отключившийся молча,
    не отличить от предохранителя, которому нечего было сказать.
    """
    if not pool or not owner_id or not account_id or not event_type:
        return False
    res, err = None, None
    for _attempt in (1, 2):
        try:
            res = await pool.execute(
                "INSERT INTO restriction_events"
                "(owner_id, account_id, event_type, severity, details) "
                "SELECT $1, $2, $3, $4, $5::jsonb WHERE NOT EXISTS ("
                "  SELECT 1 FROM restriction_events WHERE account_id=$2 "
                "   AND event_type=$3 "
                "   AND created_at > now() - make_interval(mins => $6))",
                int(owner_id), int(account_id), event_type, severity,
                json.dumps(details or {}, ensure_ascii=False),
                int(max(0, dedup_minutes)))
            err = None
            break
        except Exception as e:
            err = e
            if _attempt == 1:
                # Повтор безопасен: вставка условная (NOT EXISTS в окне
                # дедупа), а читатели считают РАЗНЫЕ аккаунты и EXISTS —
                # лишняя строка никому не врёт.
                await asyncio.sleep(_QUARANTINE_READ_RETRY_DELAY_S)
    if err is not None:
        log.error(
            "infra_memory: ограничение НЕ ЗАПИСАНО owner=%s acc=%s type=%s (%s) — "
            "аккаунт не уйдёт в карантин, и волна банов его не посчитает",
            owner_id, account_id, event_type, err)
        try:
            # Счётчик, рост которого сторож воркера доносит до владельца
            # словами (op_worker._PROTECTIVE_FAILURE_COUNTERS): логи он не
            # читает, а потеря этого сигнала выключает четыре предохранителя.
            from services import metrics as _m

            _m.inc("infragram_restriction_write_failures_total",
                   {"event": str(event_type)[:32]})
        except Exception:
            log.debug("infra_memory: счётчик потери сигнала не записан", exc_info=True)
        return False
    try:
        return int(str(res).rsplit(" ", 1)[-1]) > 0
    except ValueError:
        return True


# Условие карантина — ОДИН текст на оба входа (одиночный и пакетный). Разъехаться
# они не могут: пакетный запрос подставляет его как есть, одиночный зовёт пакетный.
#
# risk_cleared_at — владелец вручную снял риск («взять в работу»): считаем только
# ограничения ПОЗЖЕ этой отметки, иначе ручной сброс не работал бы (кнопка чистит
# кулдаун, а карантин по старым событиям держал аккаунт вне операций — жалоба
# «кулдаун не сбрасывается»). Событие свежее сброса снова уводит аккаунт в
# карантин — это правильно.
# Окно карантина в сутках — ОДНО число на гейт и на пульс.
#
# ЧТО ЛОМАЛОСЬ. Гейт (`quarantined_accounts`) считал карантином ограничение за
# последние трое суток, а экран здоровья (`get_account_health`) выносил вердикт
# «Карантин» по своему окну в семь суток. С четвёртых по седьмые сутки после
# ограничения владелец читал на экране аккаунта «аккаунт на паузе», подсказку
# «дайте отлежаться» и плашку в мини-аппе — а все двери выбора этот аккаунт уже
# брали и работали им. Экран описывал не то поведение, которое у системы есть.
#
# «Карантин» — утверждение о том, возьмут ли аккаунт в работу, поэтому окно у
# вердикта обязано быть то же, что у гейта. Более широкое окно пульса остаётся
# для мягких сигналов (флуды, несерьёзные ограничения) — они дают «Под риском».
QUARANTINE_DAYS = 3
# Пауза перед вторым чтением карантина. Один запрос на операцию, а не на
# аккаунт, поэтому повтор ничего не стоит; близнецы этого числа —
# op_worker._JOURNAL_READ_RETRY_DELAY_S и
# operation_bus._CHAIN_READ_RETRY_DELAY_S, логика та же.
_QUARANTINE_READ_RETRY_DELAY_S = 0.5

_QUARANTINE_WHERE = (
    "re.created_at > NOW() - make_interval(days => $2) "
    "AND (a.risk_cleared_at IS NULL OR re.created_at > a.risk_cleared_at) "
    "AND (re.severity='critical' OR re.event_type ILIKE '%ban%' "
    "OR re.event_type ILIKE '%block%' OR re.event_type ILIKE '%restrict%')"
)


async def quarantined_accounts(
    pool, account_ids, *, days: int = QUARANTINE_DAYS, strict: bool = False,
) -> set[int]:
    """Кто из `account_ids` под карантином — ОДНИМ запросом.

    ЗАЧЕМ ПАКЕТНЫЙ ВХОД. Гейт стоит перед КАЖДОЙ массовой операцией и на экране
    флота, то есть проверяется не аккаунт, а весь список сразу. Поштучная
    проверка давала по round-trip на аккаунт: на флоте в 200 аккаунтов это 200
    запросов подряд перед действием (и столько же на каждую отрисовку экрана).

    И дело не только в ожидании. Поштучная проверка живёт под `except: False`,
    то есть любой сбой читается как «аккаунт чист». Пул — 20 соединений с
    command_timeout 30 с: двести одновременных проверок (а именно так их звали
    через `asyncio.gather`) выедают пул целиком, свои же запросы начинают
    упираться в таймаут — и гейт отвечает «все чисты» ровно на том флоте, где
    он нужнее всего. То есть предохранитель отключал себя под нагрузкой, молча.

    Справочное чтение по умолчанию совместимо со старым контрактом: при сбое
    возвращает пустое множество. Для допуска к действию `strict=True` поднимает
    ошибку после повтора, чтобы не выдавать отсутствие данных за разрешение.

    НО СНАЧАЛА ПОВТОР, И НЕ ШЁПОТОМ. Fail-open означает, что одно неудачное
    чтение отвечает «все чисты» — и продукт берёт в работу аккаунт с
    подтверждённым ограничением, то есть ровно тот риск, от которого гейт и
    поставлен. Блип к базе лечится повтором, а стоит он здесь ничего: это один
    запрос на операцию, а не на аккаунт. Если и повтор не прошёл, выбор
    остаётся прежним (не держим флот из-за отсутствия данных), но запись об
    этом — `error` с прямой формулировкой, а не `debug`: предохранитель,
    который отключился молча, не отличить от предохранителя, который разрешил.
    """
    if not pool or not account_ids:
        return set()
    try:
        ids = sorted({int(a) for a in account_ids if a})
    except (TypeError, ValueError):
        return set()
    if not ids:
        return set()
    rows, err = None, None
    for _attempt in (1, 2):
        try:
            rows = await pool.fetch(
                "SELECT DISTINCT re.account_id FROM restriction_events re "
                "JOIN tg_accounts a ON a.id = re.account_id "
                "WHERE re.account_id = ANY($1::bigint[]) AND " + _QUARANTINE_WHERE,
                ids, int(days))
            err = None
            break
        except Exception as e:
            err = e
            if _attempt == 1:
                await asyncio.sleep(_QUARANTINE_READ_RETRY_DELAY_S)
    if err is not None:
        if strict:
            raise RuntimeError("Карантин аккаунтов не удалось проверить") from err
        log.error(
            "infra_memory: карантин НЕ ПРОВЕРЕН для %d аккаунт(ов) (%s) — гейт "
            "ответил «все чисты», и в работу может уйти аккаунт с "
            "подтверждённым ограничением", len(ids), err)
        return set()
    out: set[int] = set()
    for r in rows or ():
        try:
            out.add(int(r["account_id"]))
        except (TypeError, ValueError, KeyError):
            continue
    return out


async def is_account_quarantined(pool, account_id: int, *, days: int = QUARANTINE_DAYS) -> bool:
    """Fail-open: True только при недавнем СЕРЬЁЗНОМ ограничении (critical severity
    или event_type про ban/block/restrict) за последние `days` суток.

    Один аккаунт — частный случай пакетной проверки выше, и условие у них общее:
    два отдельных запроса однажды разъехались бы, а от этого условия зависит,
    возьмёт ли продукт в работу аккаунт с подтверждённым ограничением.

    Fail-open — принципиально: любая ошибка/отсутствие сигнала → False (НЕ блокируем).
    """
    if not pool or not account_id:
        return False
    try:
        acc = int(account_id)
    except (TypeError, ValueError):
        return False
    return acc in await quarantined_accounts(pool, [acc], days=days)


# Сводка пульса на главной: короткий кэш на владельца + один расчёт на всех
# одновременных ждущих. При открытии главной сводку просят дашборд, итоги и
# «требует внимания» почти одновременно, и каждый считал весь флот заново
# (замер 08.11.2026: 10 владельцев открывают главную — 4,4 с до последнего
# ответа, цикл событий процесса стоит до 0,3 с, а в нём же живёт бот).
# Срок короткий: пульс — живой сигнал, а кэш ответов мини-аппа и так 30 с.
# Действие владельца в мини-аппе сносит запись (`drop_health_summary`
# зовётся из общего сброса кэша пользователя), так что своё действие он
# видит сразу. Только сводка: поштучный вердикт по-прежнему считается свежим.
HEALTH_SUMMARY_TTL_S = 10.0
_health_summary_cache: dict[int, tuple[float, dict]] = {}
_health_summary_inflight: dict[int, asyncio.Future] = {}


def drop_health_summary(owner_id=None) -> None:
    """Забыть сводку пульса владельца (None — всех)."""
    if owner_id is None:
        _health_summary_cache.clear()
        return
    try:
        _health_summary_cache.pop(int(owner_id), None)
    except (TypeError, ValueError):
        pass


async def get_account_health_summary(pool, owner_id: int) -> dict:
    """Сводка пульса {healthy, at_risk, quarantine, total, avg_score}.

    avg_score — средний балл пульса 0..1 (None, когда активных аккаунтов нет):
    его выводит дашборд как «здоровье флота». Вердикт тот же, что у
    `get_account_health` — это его итог, а не второй расчёт.
    """
    oid = int(owner_id or 0)
    now = time.monotonic()
    hit = _health_summary_cache.get(oid)
    if hit and now - hit[0] < HEALTH_SUMMARY_TTL_S:
        return dict(hit[1])
    fut = _health_summary_inflight.get(oid)
    if fut is not None:
        return dict(await asyncio.shield(fut))
    fut = asyncio.get_running_loop().create_future()
    _health_summary_inflight[oid] = fut
    try:
        full = await get_account_health(pool, oid)
        accs = full.get("accounts") or []
        out = dict(full.get("summary") or {})
        out["avg_score"] = (sum(float(a.get("score") or 0) for a in accs) / len(accs)
                            if accs else None)
        # Сбой расчёта отдаёт пустой ответ — его не запоминаем, иначе
        # блип базы держал бы «0 аккаунтов» весь срок кэша. Пустой флот
        # пересчитывается каждый раз: это один дешёвый запрос.
        if accs:
            _health_summary_cache[oid] = (time.monotonic(), out)
        fut.set_result(out)
        return dict(out)
    except BaseException as e:
        if not fut.done():
            fut.set_exception(e)
            fut.exception()  # пометить извлечённым: ждущих может не быть
        raise
    finally:
        _health_summary_inflight.pop(oid, None)


async def get_account_health(pool, owner_id: int, *, days: int = 7,
                             account_ids=None) -> dict:
    """Риск-пульс всех активных аккаунтов владельца — единый сигнал здоровья.

    Агрегирует поверх иммунных таблиц (read-only, продюсеры не трогаем):
      - restriction_events: critical/ban/block/restrict → карантин; warning → риск;
      - account_flood_log: частые флуд-ожидания → риск.
    Ограничения и флуды СТАРШЕ tg_accounts.risk_cleared_at не считаются: владелец
    снял риск вручную (кнопка «Сбросить кулдаун»), и пульс обязан это показать.
    score 0..1 (1 = здоров). status: quarantine|at_risk|healthy.
    Возвращает {accounts:[...], summary:{healthy, at_risk, quarantine, total}}.

    account_ids — посчитать пульс только для этих аккаунтов (тот же вердикт,
    те же правила). Нужен странице списка: ей пульс нужен для 100 строк, а
    считался для всего флота владельца — на 10 000 аккаунтов это ~200 мс на
    каждую страницу и подгрузку. summary тогда описывает только эти id.
    None — весь флот, как раньше. Пустой список — пустой ответ без запроса.
    """
    empty = {"accounts": [], "summary": {"healthy": 0, "at_risk": 0,
                                         "quarantine": 0, "total": 0}}
    if not pool or not owner_id:
        return empty
    ids = None
    if account_ids is not None:
        ids = sorted({int(x) for x in account_ids})
        if not ids:
            return empty
    try:
        # ОДИН проход по журналам вместо четырёх вложенных подзапросов на
        # каждую строку флота. Замер 08.11.2026 на живой базе (10 000
        # аккаунтов, 50 000 ограничений, 100 000 флудов): старая форма стоила
        # ~120 мс SQL на КАЖДЫЙ вызов, а зовут его список аккаунтов, дашборд,
        # итоги и «требует внимания» — при открытии главной 4–6 раз подряд.
        # Окна те же: `restrictions`/`severe`/`floods` — за $2 дней,
        # `severe_gate` — за $3 (окно гейта), и всё после risk_cleared_at.
        # Эквивалентность старой форме держит
        # tests/test_account_health_is_one_pass_postgres.py.
        rows = await pool.fetch(
            """
            WITH acc AS (
              SELECT a.id, a.phone, COALESCE(a.acc_status,'active') AS acc_status,
                a.trust_score,
                -- Без строки сессии аккаунт не подключается НИ к чему: его не
                -- берёт ни одна дверь выбора. Пульс об этом не спрашивал и
                -- показывал такой аккаунт здоровым.
                (a.session_str IS NOT NULL AND a.session_str <> '') AS has_session,
                -- истёк ли кулдаун: acc_status='cooldown' с прошедшим окном НЕ риск
                (a.cooldown_until IS NOT NULL AND a.cooldown_until > NOW()) AS cd_active,
                -- risk_cleared_at — владелец вручную снял риск («взять в работу»).
                -- Тот же фильтр, что в is_account_quarantined.
                a.risk_cleared_at
              FROM tg_accounts a
              WHERE a.owner_id=$1 AND a.is_active=TRUE
                AND ($4::int[] IS NULL OR a.id = ANY($4::int[]))
            ),
            re AS (
              SELECT r.account_id,
                COUNT(*) FILTER (
                  WHERE r.created_at > NOW() - make_interval(days => $2)) AS restrictions,
                COUNT(*) FILTER (
                  WHERE r.created_at > NOW() - make_interval(days => $2)
                    AND (r.severity='critical' OR r.event_type ILIKE '%ban%'
                         OR r.event_type ILIKE '%block%'
                         OR r.event_type ILIKE '%restrict%')) AS severe,
                -- То же серьёзное ограничение, но в окне ГЕЙТА ($3), а не экрана.
                -- Вердикт «Карантин» стоит на нём: он обязан значить ровно то же,
                -- что значит отказ дверей выбора взять аккаунт в работу.
                COUNT(*) FILTER (
                  WHERE r.created_at > NOW() - make_interval(days => $3)
                    AND (r.severity='critical' OR r.event_type ILIKE '%ban%'
                         OR r.event_type ILIKE '%block%'
                         OR r.event_type ILIKE '%restrict%')) AS severe_gate
              FROM restriction_events r
              JOIN acc a ON a.id = r.account_id
              WHERE r.created_at > NOW() - make_interval(days => GREATEST($2, $3))
                AND (a.risk_cleared_at IS NULL OR r.created_at > a.risk_cleared_at)
              GROUP BY r.account_id
            ),
            fl AS (
              SELECT f.account_id, COUNT(*) AS floods
              FROM account_flood_log f
              JOIN acc a ON a.id = f.account_id
              WHERE f.created_at > NOW() - make_interval(days => $2)
                AND (a.risk_cleared_at IS NULL OR f.created_at > a.risk_cleared_at)
              GROUP BY f.account_id
            )
            SELECT a.id, a.phone, a.acc_status, a.trust_score, a.has_session,
                   a.cd_active,
                   COALESCE(re.restrictions, 0) AS restrictions,
                   COALESCE(re.severe, 0) AS severe,
                   COALESCE(re.severe_gate, 0) AS severe_gate,
                   COALESCE(fl.floods, 0) AS floods
            FROM acc a
            LEFT JOIN re ON re.account_id = a.id
            LEFT JOIN fl ON fl.account_id = a.id
            ORDER BY a.id
            """, owner_id, days, QUARANTINE_DAYS, ids)
    except Exception as e:
        log.warning("get_account_health owner=%s: %s", owner_id, e)
        return empty

    accounts = []
    healthy = at_risk = quarantine = 0
    for r in rows:
        severe = int(r["severe"] or 0)
        severe_gate = int(r["severe_gate"] or 0)
        restr = int(r["restrictions"] or 0)
        floods = int(r["floods"] or 0)
        acc_status = (r["acc_status"] or "active").lower()
        # acc_status тоже сигнал здоровья (его ставят warmer/recovery/op_worker):
        # мёртвый статус → карантин; cooldown/warming → риск.
        #
        # Набор мёртвых статусов берём из единственного места
        # (`account_status.DEAD_STATUSES`): свой список здесь не включал
        # `spamblock`, и аккаунт, получивший спам-блок после PEER_FLOOD,
        # показывался на приборном щитке ЗДОРОВЫМ — при том что операции его
        # уже не брали, а экран флота называл мёртвым. Первые семь дней его
        # спасал счётчик флудов, потом он уезжал в «здоров» навсегда.
        status_bad = _acc_status_mod.is_dead(acc_status)
        status_risk = acc_status == "warming"
        # 'cooldown' — риск ТОЛЬКО пока окно кулдауна не истекло (иначе давний
        # FloodWait держал бы «Под риском» бесконечно до heal-цикла монитора).
        if acc_status == "cooldown" and r.get("cd_active"):
            status_risk = True
        # trust_score (0..1, ставится trust_engine): низкий траст — тоже риск.
        # Единый пульс сводит restriction_events + acc_status + flood + trust.
        try:
            trust = float(r["trust_score"]) if r["trust_score"] is not None else 1.0
        except (TypeError, ValueError):
            trust = 1.0
        low_trust = trust < 0.4
        # Последний разрозненный орган — in-memory account_health.health_score
        # (0..100, у неизвестных = 100). Сводим и его в единый пульс: <10 = мёртв
        # (карантин), <30 = риск. process-local (может быть пустым на свежем воркере
        # → 100 = нейтрально, никогда не флагает ложно).
        # Пороги — из account_health: там же их читает экран снятия пауз, и
        # разойтись им нельзя (иначе пульс держит аккаунт, а кнопка, которая
        # его освобождает, его не показывает).
        hscore, dead_score, weak_score = 100.0, 10.0, 30.0
        try:
            from services import account_health as _ah
            hscore = float(_ah.get_health(r["id"]).health_score)
            dead_score = float(_ah.QUARANTINE_SCORE)
            weak_score = float(_ah.RISK_SCORE)
        except Exception:
            hscore = 100.0
        no_session = not bool(r.get("has_session", True))
        # Причину называем ЗДЕСЬ, рядом с решением, а не оставляем экрану
        # догадываться. Экран аккаунта писал «иммунная система зафиксировала
        # риск» всякий раз, когда причиной были статус, отсутствие сессии или
        # счётчик здоровья: владелец читал «аккаунт на паузе» без причины и
        # получал совет «дайте отлежаться 3+ дней», который для мёртвой сессии
        # не делает ничего. Коды — для экрана, текст — для владельца.
        codes: list[str] = []
        reasons: list[str] = []
        if no_session:
            codes.append("no_session")
            reasons.append("нет строки сессии — аккаунт не подключён")
        if status_bad:
            codes.append("acc_status")
            reasons.append(_acc_status_mod.ru_label(acc_status))
        if severe_gate:
            codes.append("severe")
            reasons.append(
                f"серьёзных ограничений за {int(QUARANTINE_DAYS)} дн.: {severe_gate}")
        elif severe:
            # Ограничение было, но окно гейта уже прошло: двери аккаунт берут,
            # и называть это карантином значит врать владельцу про поведение.
            codes.append("severe_past")
            reasons.append(
                f"серьёзное ограничение было за {int(days)} дн. ({severe}), "
                f"окно паузы уже прошло")
        if hscore < dead_score:
            codes.append("failing")
            reasons.append(f"действия подряд не проходят (здоровье {int(hscore)}/100)")
        if restr and not severe:
            codes.append("restrictions")
            reasons.append(f"ограничений за {int(days)} дн.: {restr}")
        if floods:
            codes.append("floods")
            reasons.append(f"FloodWait за {int(days)} дн.: {floods}")
        if status_risk:
            codes.append("status_risk")
            reasons.append("идёт прогрев" if acc_status == "warming"
                           else "активная пауза после ограничения")
        if low_trust:
            codes.append("low_trust")
            reasons.append(f"низкое доверие: {int(trust * 100)}%")
        if dead_score <= hscore < weak_score:
            codes.append("weak")
            reasons.append(f"слабое здоровье: {int(hscore)}/100")

        if severe_gate or status_bad or no_session or hscore < dead_score:
            status, score = "quarantine", 0.2
            quarantine += 1
        elif (severe or restr or floods >= 3 or status_risk or low_trust
              or hscore < weak_score):
            status, score = "at_risk", min(0.5, trust)
            at_risk += 1
        elif floods:
            status, score = "at_risk", 0.7
            at_risk += 1
        else:
            status, score = "healthy", round(min(1.0, 0.7 + trust * 0.3), 3)
            healthy += 1
        # Пройдёт ли это само. Отлежаться помогает ограничениям, флудам и паузе;
        # мёртвый статус, отсутствие сессии и хронические отказы ждать
        # бессмысленно — там нужно действие владельца, и совет обязан быть
        # другим, иначе аккаунт стоит ровно столько, сколько владелец ждёт.
        needs_owner = bool(no_session or status_bad or hscore < dead_score)
        # Что именно делать — говорим здесь же: экран не знает, какая из причин
        # сработала, и раньше на любую печатал «дайте отлежаться 3+ дней».
        if no_session:
            advice = ("Переподключите сессию аккаунта — без неё он не работает "
                      "нигде.")
        elif status_bad and acc_status in _acc_status_mod.LOST_STATUSES:
            advice = ("Аккаунт потерян безвозвратно — отключите его и работайте "
                      "другими.")
        elif status_bad and acc_status in _acc_status_mod.RESTRICTED_STATUSES:
            advice = ("Ограничение снимается: дождитесь или займитесь "
                      "реабилитацией. Удалять аккаунт не нужно.")
        elif status_bad:
            advice = "Переимпортируйте сессию аккаунта — текущая недействительна."
        elif hscore < dead_score:
            advice = ("Счётчик отказов живёт в памяти процесса: нажмите «Снять "
                      "паузу» на этом аккаунте и запустите щадящий прогрев.")
        elif status == "quarantine":
            advice = (f"Дайте аккаунту отлежаться ({int(QUARANTINE_DAYS)}+ дней "
                      f"без действий) или запустите щадящий прогрев — пульс "
                      f"снимет паузу сам.")
        elif status == "at_risk":
            advice = "Снизьте нагрузку и запустите прогрев — риск спадёт сам."
        else:
            advice = ""
        accounts.append({
            "account_id": r["id"], "phone": r["phone"],
            "status": status, "score": score, "acc_status": acc_status,
            "trust_score": round(trust, 3),
            "restrictions": restr, "floods": floods,
            "has_session": not no_session,
            "reason_codes": codes,
            "reason": "; ".join(reasons),
            "needs_owner": needs_owner,
            "advice": advice,
        })
    # худшие — вперёд (для приборного щитка)
    accounts.sort(key=lambda a: a["score"])
    return {"accounts": accounts,
            "summary": {"healthy": healthy, "at_risk": at_risk,
                        "quarantine": quarantine, "total": len(accounts)}}
