"""Канарейка для массовых возможностей и их быстрый откат.

* **пакетный инвайт** (`INVITE_BULK_API`, mass_inviter_engine) — один
  InviteToChannelRequest на весь батч вместо запроса на цель. С 16.12.2026 это
  путь по умолчанию: владелец задаёт размер батча как «сколько людей за одно
  нажатие», так работает и клиент Telegram. Выключатель
  (`INVITE_BULK_KILL` или platform_settings.invite_bulk_kill) и
  `INVITE_BULK_API=0` возвращают поштучный путь без деплоя; автоматический
  предохранитель делает то же в процессе после серии флудов или откатов.
* **горизонтальный исполнитель** (`OP_SHARDED_EXECUTOR`, op_worker) — операции
  разбирают все процессы, а не один держатель аренды; у НЕ-лидера потолок
  операций.

Ключи в `platform_settings` читаются с кэшем на `_SETTINGS_TTL_S` секунд, так
что выключение доходит до всех процессов за полминуты, а не за редеплой.

Каждое решение пишется в метрики (`/metrics`) и в лог — по ним видно, что
обкатка идёт штатно. Шаги обкатки и отката — docs/MASS_OPS_CANARY.md.
"""
from __future__ import annotations

import collections
import logging
import os
import threading
import time

from services import metrics

log = logging.getLogger(__name__)

_TRUE = ("1", "true", "yes", "on")
_FALSE = ("0", "false", "no", "off")

# Ключи platform_settings (рантайм, без деплоя). Пустое/отсутствующее значение —
# берём окружение.
KEY_BULK_KILL = "invite_bulk_kill"
KEY_FOLLOWER_CAP = "op_sharded_follower_max_parallel"

_SETTINGS_TTL_S = 30.0
_settings_cache: dict[str, tuple[str | None, float]] = {}


def _env_true(name: str) -> bool:
    return str(os.getenv(name, "")).strip().lower() in _TRUE


def _env_text(name: str, default: str = "") -> str:
    from config import env_text
    return str(env_text(name, default) or "")


def _clamp_int(raw, lo: int, hi: int) -> int | None:
    try:
        return max(lo, min(int(str(raw).strip()), hi))
    except (TypeError, ValueError):
        return None


async def _setting(pool, key: str) -> str | None:
    """Значение из platform_settings с коротким кэшем. Сбой БД — прошлое
    значение (или None): канарейка не повод ронять операцию, а выключатель,
    однажды прочитанный, не должен «забыться» из-за сетевого блипа."""
    now = time.monotonic()
    cached = _settings_cache.get(key)
    if cached is not None and now - cached[1] < _SETTINGS_TTL_S:
        return cached[0]
    if pool is None:
        return cached[0] if cached else None
    try:
        row = await pool.fetchrow(
            "SELECT value FROM platform_settings WHERE key=$1", key)
        val = (str(row["value"]).strip() if row and row["value"] is not None
               else None) or None
    except Exception as e:
        log.warning("mass_rollout: platform_settings[%s] не прочитан (%s)",
                    key, str(e)[:80])
        return cached[0] if cached else None
    _settings_cache[key] = (val, now)
    return val


# ── Пакетный инвайт: решение на операцию ─────────────────────────────────────

async def bulk_killed(pool) -> bool:
    """Выключатель пакетного пути — проверяется и на каждом батче идущей
    операции, чтобы откат доходил до неё за TTL кэша, а не на рестарте."""
    if _env_true("INVITE_BULK_KILL"):
        return True
    return ((await _setting(pool, KEY_BULK_KILL)) or "").lower() in _TRUE


def bulk_env_off() -> bool:
    """INVITE_BULK_API явно выключен (0/false/no/off): поштучный путь."""
    return _env_text("INVITE_BULK_API").strip().lower() in _FALSE


async def bulk_invite_decision(pool, op_id, owner_id, explicit: bool | None
                               ) -> tuple[bool, str]:
    """Идти ли этой операции пакетным путём. Возвращает (решение, причина).

    С 16.12.2026 пакет — путь ПО УМОЛЧАНИЮ. Владелец: «размер батча — сколько
    людей приглашается за один раз, как в Telegram: выбрал 30 человек, нажал
    одну кнопку». Один запрос на батч — ровно то, что делает клиент Telegram.
    Откат остаётся быстрым и без деплоя.

    Порядок важен: выключатель сильнее всего, даже явного bulk_api=True у
    операции — иначе откат не откатывал бы то, что включили вручную.
      1. kill   — INVITE_BULK_KILL=1 или platform_settings.invite_bulk_kill=1;
      2. explicit — у операции явно задан bulk_api;
      3. env_off — INVITE_BULK_API явно выключен (0/false/no/off);
      4. default — пакетом.
    """
    if await bulk_killed(pool):
        decision = (False, "kill")
    elif explicit is not None:
        decision = (bool(explicit), "explicit")
    elif bulk_env_off():
        decision = (False, "env_off")
    else:
        decision = (True, "default")
    metrics.inc("infragram_invite_bulk_decisions_total",
                {"path": "bulk" if decision[0] else "single", "reason": decision[1]})
    if decision[0] or decision[1] == "kill":
        log.info("invite op=%s owner=%s: пакетный путь=%s (%s)",
                 op_id, owner_id, "да" if decision[0] else "нет", decision[1])
    return decision


def bulk_max_batch() -> int:
    """Сколько людей уходит в одном запросе Telegram. Батч крупнее делится на
    такие куски, и куски идут подряд, без пауз между ними: для владельца это
    по-прежнему один батч. 100 — столько за раз добавляют клиенты Telegram."""
    return _clamp_int(_env_text("INVITE_BULK_MAX_BATCH", "100"), 2, 200) or 100


# ── Пакетный инвайт: автоматический предохранитель (в памяти процесса) ───────
#
# Ручной выключатель срабатывает, когда человек увидел график. Предохранитель —
# когда график ещё рисуется: окно последних пакетных батчей, и если в нём
# набралось флудов или откатов на поштучный путь больше порога, пакет в ЭТОМ
# процессе выключается на время остывания. Цели при этом не теряются —
# invite_batch просто идёт поштучным путём, как до флага.

_WINDOW = 20
_lock = threading.Lock()
_recent: collections.deque[str] = collections.deque(maxlen=_WINDOW)
_open_until = 0.0


def _breaker_cfg() -> tuple[int, int, float, float]:
    flood_max = _clamp_int(os.getenv("INVITE_BULK_BREAKER_FLOODS", "3"), 1, _WINDOW) or 3
    min_samples = _clamp_int(os.getenv("INVITE_BULK_BREAKER_MIN_SAMPLES", "6"), 1, _WINDOW) or 6
    fallback_share = (_clamp_int(os.getenv("INVITE_BULK_BREAKER_FALLBACK_PCT", "50"), 1, 100)
                      or 50) / 100.0
    cooldown = float(_clamp_int(os.getenv("INVITE_BULK_BREAKER_COOLDOWN_SEC", "21600"),
                                60, 7 * 86400) or 21600)
    return flood_max, min_samples, fallback_share, cooldown


def bulk_breaker_open() -> bool:
    with _lock:
        return time.monotonic() < _open_until


def record_bulk_batch(outcome: str) -> None:
    """Исход пакетного батча: ok | fallback | peer_flood | flood_wait | fatal.

    Никогда не бросает — учёт не должен ронять инвайт.
    """
    global _open_until
    try:
        metrics.inc("infragram_invite_bulk_batches_total", {"outcome": outcome})
        flood_max, min_samples, fallback_share, cooldown = _breaker_cfg()
        with _lock:
            _recent.append(outcome)
            n = len(_recent)
            floods = sum(1 for o in _recent if o in ("peer_flood", "flood_wait"))
            fallbacks = sum(1 for o in _recent if o == "fallback")
            trip = floods >= flood_max or (
                n >= min_samples and fallbacks / n >= fallback_share)
            if trip and time.monotonic() >= _open_until:
                _open_until = time.monotonic() + cooldown
                _recent.clear()
            else:
                trip = False
        if trip:
            metrics.inc("infragram_invite_bulk_breaker_trips_total")
            log.error(
                "invite: пакетный путь ВЫКЛЮЧЕН предохранителем на %d мин "
                "(флудов %d, откатов на поштучный %d из %d последних батчей). "
                "Инвайт продолжается поштучно.",
                int(cooldown // 60), floods, fallbacks, n)
        metrics.gauge("infragram_invite_bulk_breaker_open", 1.0 if bulk_breaker_open() else 0.0)
    except Exception:
        pass


def _reset_for_tests() -> None:
    global _open_until
    with _lock:
        _recent.clear()
        _open_until = 0.0
    _settings_cache.clear()


# ── Горизонтальный исполнитель: потолок у не-лидера ─────────────────────────

_last_cap_logged: list = [None]


async def sharded_follower_cap(pool, max_parallel: int) -> int:
    """Сколько операций одновременно может держать процесс БЕЗ лидерства.

    По умолчанию 1: при включённом OP_SHARDED_EXECUTOR лидер работает как
    раньше, а каждый дополнительный процесс берёт по одной операции — канарейка
    по объёму. Поднимается ключом platform_settings
    op_sharded_follower_max_parallel (без деплоя) или OP_SHARDED_FOLLOWER_MAX_PARALLEL.
    0 — «слить»: не-лидеры не берут новых операций и доигрывают текущие. Это
    мягкий откат без рестарта; жёсткий — OP_SHARDED_EXECUTOR=0 на всех репликах.
    """
    raw = await _setting(pool, KEY_FOLLOWER_CAP)
    if raw is None:
        raw = os.getenv("OP_SHARDED_FOLLOWER_MAX_PARALLEL", "1")
    cap = _clamp_int(raw, 0, max_parallel)
    if cap is None:
        cap = min(1, max_parallel)
    metrics.gauge("infragram_executor_follower_cap", float(cap))
    if _last_cap_logged[0] != cap:
        _last_cap_logged[0] = cap
        log.info("op_worker: потолок операций не-лидера = %d (из %d)", cap, max_parallel)
    return cap
