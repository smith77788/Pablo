"""Глобальный губернатор темпа — недостающий актуатор контура обратной связи.

Риск бана (infra_pressure.compute_pressure, 0–100) уже используется как
ЖЁСТКИЙ гейт на входе операции (is_ready_for_op). Но у запущенных операций
тормоза не было: пресс только «пускал/не пускал», а не замедлял. Губернатор
закрывает разрыв — отдаёт живой МНОЖИТЕЛЬ темпа по owner-wide давлению, который
op_worker применяет к паузам между действиями. Один регулятор поверх ВСЕХ
одновременных операций владельца, а не пер-операция.

Множитель кэшируется коротко (TTL), поэтому его можно спрашивать хоть на каждое
действие без нагрузки на БД.
"""
from __future__ import annotations

import asyncio
import logging
import time

import asyncpg

log = logging.getLogger(__name__)

_TTL = 45.0                       # сек: как долго держим множитель в кэше
_CACHE: dict[int, tuple[float, float]] = {}   # owner_id -> (expires_monotonic, mult)

# Пороги давления → множитель паузы. Плавно: 25/40/60/80.
_STEPS = ((80, 4.0), (60, 2.5), (40, 1.6), (25, 1.2))


# Бережный режим владельца (schema_v397): паузы не короче этого множителя.
CAREFUL_MULT = 1.6


async def careful_mode(pool: asyncpg.Pool, owner_id: int) -> bool:
    """Включён ли у владельца бережный режим флота. Сбой чтения — «нет»:
    автоматика давления и шторма работает и без него."""
    try:
        return bool(await pool.fetchval(
            "SELECT careful FROM fleet_safety WHERE owner_id=$1", int(owner_id)))
    except Exception as e:
        log.debug("fleet_governor: careful_mode failed owner=%s: %s", owner_id, e)
        return False


async def set_careful_mode(pool: asyncpg.Pool, owner_id: int, careful: bool) -> None:
    await pool.execute(
        "INSERT INTO fleet_safety(owner_id, careful, updated_at) VALUES($1,$2,now()) "
        "ON CONFLICT (owner_id) DO UPDATE SET careful=EXCLUDED.careful, updated_at=now()",
        int(owner_id), bool(careful))
    invalidate(owner_id)


def multiplier_for_score(score: int) -> float:
    for thr, mult in _STEPS:
        if score >= thr:
            return mult
    return 1.0


def level_for_multiplier(mult: float) -> str:
    if mult >= 2.5:
        return "red"
    if mult > 1.0:
        return "amber"
    return "green"


async def tempo_multiplier(pool: asyncpg.Pool, owner_id: int) -> float:
    """Живой множитель темпа для флота владельца (≥1.0). Кэш на _TTL сек."""
    if not owner_id:
        return 1.0
    now = time.monotonic()
    hit = _CACHE.get(owner_id)
    if hit and hit[0] > now:
        return hit[1]
    mult = 1.0
    try:
        from services.infra_pressure import compute_pressure
        p = await compute_pressure(pool, owner_id)
        mult = multiplier_for_score(int(p.get("score", 0) or 0))
    except Exception as e:
        log.debug("fleet_governor: pressure failed owner=%s: %s", owner_id, e)
    # Anti-Storm — событийный клэмп поверх инерционного давления. Волна банов
    # ловится хуком мгновенно и держит резкий множитель фиксированное окно;
    # берём более сильный из двух, чтобы шторм не «размылся» медленным прессом.
    try:
        from services import anti_storm
        storm_mult = (await anti_storm.current(pool, owner_id)).get("mult", 1.0)
        mult = max(mult, float(storm_mult or 1.0))
    except Exception as e:
        log.debug("fleet_governor: anti_storm failed owner=%s: %s", owner_id, e)
    if await careful_mode(pool, owner_id):
        mult = max(mult, CAREFUL_MULT)
    _CACHE[owner_id] = (now + _TTL, mult)
    return mult


def invalidate(owner_id: int) -> None:
    """Сбросить кэш (напр. после зафиксированного бана — чтобы притормозить сразу)."""
    _CACHE.pop(owner_id, None)


async def status(pool: asyncpg.Pool, owner_id: int) -> dict:
    """Состояние губернатора для UI: уровень, множитель, из чего сложилось."""
    from services.infra_pressure import compute_pressure
    from services import anti_storm
    # Давление и шторм независимы — читаем разом, а не друг за другом.
    p, storm, careful = await asyncio.gather(
        compute_pressure(pool, owner_id),
        anti_storm.current(pool, owner_id),
        careful_mode(pool, owner_id),
        return_exceptions=True,
    )
    careful = careful is True
    if isinstance(p, BaseException):
        p = {}
    if isinstance(storm, BaseException):
        storm = {"level": "calm", "mult": 1.0, "until": None}
    score = int(p.get("score", 0) or 0)
    mult = multiplier_for_score(score)
    storm_mult = float(storm.get("mult", 1.0) or 1.0)
    mult = max(mult, storm_mult)
    auto_mult = mult
    if careful:
        mult = max(mult, CAREFUL_MULT)
    # Уровень — по автоматике: бережный режим выбран владельцем, это не тревога.
    level = level_for_multiplier(auto_mult)
    out = {
        "score": score,
        "multiplier": mult,
        "level": level,
        "label": p.get("level_label", "Норма"),
        "emoji": p.get("level_emoji", "🟢"),
        "breakdown": p.get("breakdown", {}),
        "explain": _explain(level, mult),
        "careful": careful,
    }
    if careful and level == "green":
        out["explain"] = (f"Бережный режим: паузы между действиями ×{_mult_ru(CAREFUL_MULT)} "
                          "от обычных — операции идут медленнее, аккаунты живут дольше.")
    if storm_mult > 1.0:
        out["storm"] = storm
        out["explain"] = (
            f"🌩 Anti-Storm: обнаружена волна банов — флот в защитном режиме "
            f"(темп ×{_mult_ru(storm_mult)}). Переждём чистку, чтобы не жечь остальные "
            "аккаунты; режим снимется сам.")
    return out


def _mult_ru(mult: float) -> str:
    """Множитель темпа по-русски: «1,5», а не «1.5».

    Строка уходит прямо в баннер мини-аппа и в сообщения бота, то есть её
    читает владелец, а десятичная точка в русском тексте — чужая.
    """
    return f"{mult:g}".replace(".", ",")


def _explain(level: str, mult: float) -> str:
    if level == "green":
        return "Флот спокоен — операции идут в полном темпе."
    if level == "amber":
        return (f"Повышенный риск бана — темп замедлен ×{_mult_ru(mult)} "
                "(паузы между действиями длиннее, чтобы не жечь флот).")
    return (f"Высокий риск бана — темп резко снижен ×{_mult_ru(mult)}. "
            "Флот бережётся; новые рисковые операции лучше отложить.")
