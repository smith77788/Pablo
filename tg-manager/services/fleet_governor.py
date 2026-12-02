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
# Силу выбирает владелец (schema_v398); normal — прежнее поведение.
CAREFUL_MULT = 1.6
CAREFUL_STRENGTH = {"soft": 1.3, "normal": 1.6, "strong": 2.0}
# Общий суточный потолок ЛС на аккаунт нельзя задрать выше инженерного
# максимума: защита не должна превращаться в «разрешаю больше, чем безопасно».
DAILY_DM_CAP_MAX = 50


def careful_mult_for(strength: str) -> float:
    return CAREFUL_STRENGTH.get(str(strength or "normal"), CAREFUL_MULT)


async def careful_mode(pool: asyncpg.Pool, owner_id: int) -> bool:
    """Включён ли у владельца бережный режим флота. Сбой чтения — «нет»:
    автоматика давления и шторма работает и без него."""
    try:
        return bool(await pool.fetchval(
            "SELECT careful FROM fleet_safety WHERE owner_id=$1", int(owner_id)))
    except Exception as e:
        log.debug("fleet_governor: careful_mode failed owner=%s: %s", owner_id, e)
        return False


async def safety_settings(pool: asyncpg.Pool, owner_id: int) -> dict:
    """Все настройки защиты владельца разом: бережный режим, его сила, общий
    суточный потолок ЛС и радар жалоб. Сбой чтения — безопасные значения по
    умолчанию, а не отказ: экран настроек открывается всегда."""
    row = None
    try:
        row = await pool.fetchrow(
            "SELECT careful, careful_strength, daily_dm_cap, radar, warm_paths, camouflage "
            "FROM fleet_safety WHERE owner_id=$1", int(owner_id))
    except Exception as e:
        log.debug("fleet_governor: safety_settings failed owner=%s: %s", owner_id, e)
    careful = bool(row and row["careful"])
    strength = (row and row["careful_strength"]) or "normal"
    if strength not in CAREFUL_STRENGTH:
        strength = "normal"
    cap = int((row and row["daily_dm_cap"]) or 0)
    # Радар, тёплые пути и маскировка — защита, включены по умолчанию: нет
    # строки → включено.
    radar = True if row is None else bool(row["radar"])
    warm = True if row is None else bool(row["warm_paths"])
    camo = True if row is None else bool(row["camouflage"])
    return {
        "careful": careful,
        "careful_strength": strength,
        "careful_mult": careful_mult_for(strength),
        "daily_dm_cap": max(0, min(cap, DAILY_DM_CAP_MAX)),
        "radar": radar,
        "warm_paths": warm,
        "camouflage": camo,
    }


async def radar_enabled(pool: asyncpg.Pool, owner_id: int) -> bool:
    """Включён ли радар жалоб. Нет строки или сбой чтения — включён: это
    защита, и по умолчанию она работает."""
    try:
        val = await pool.fetchval(
            "SELECT radar FROM fleet_safety WHERE owner_id=$1", int(owner_id))
    except Exception as e:
        log.debug("fleet_governor: radar_enabled failed owner=%s: %s", owner_id, e)
        return True
    return True if val is None else bool(val)


async def warm_paths_enabled(pool: asyncpg.Pool, owner_id: int) -> bool:
    """Включены ли тёплые пути. Нет строки или сбой чтения — включены: защита
    по умолчанию работает."""
    try:
        val = await pool.fetchval(
            "SELECT warm_paths FROM fleet_safety WHERE owner_id=$1", int(owner_id))
    except Exception as e:
        log.debug("fleet_governor: warm_paths_enabled failed owner=%s: %s", owner_id, e)
        return True
    return True if val is None else bool(val)


async def camouflage_enabled(pool: asyncpg.Pool, owner_id: int) -> bool:
    """Включена ли поведенческая маскировка. Нет строки или сбой — включена:
    защита по умолчанию работает."""
    try:
        val = await pool.fetchval(
            "SELECT camouflage FROM fleet_safety WHERE owner_id=$1", int(owner_id))
    except Exception as e:
        log.debug("fleet_governor: camouflage_enabled failed owner=%s: %s", owner_id, e)
        return True
    return True if val is None else bool(val)


async def owner_daily_dm_cap(pool: asyncpg.Pool, owner_id: int) -> int:
    """Общий суточный потолок ЛС на аккаунт (0 — потолка нет). Используется как
    значение по умолчанию, когда операция своего лимита не задала."""
    try:
        cap = int(await pool.fetchval(
            "SELECT daily_dm_cap FROM fleet_safety WHERE owner_id=$1",
            int(owner_id)) or 0)
    except Exception as e:
        log.debug("fleet_governor: owner_daily_dm_cap failed owner=%s: %s", owner_id, e)
        return 0
    return max(0, min(cap, DAILY_DM_CAP_MAX))


async def set_careful_mode(pool: asyncpg.Pool, owner_id: int, careful: bool,
                           strength: str | None = None,
                           daily_dm_cap: int | None = None,
                           radar: bool | None = None,
                           warm_paths: bool | None = None,
                           camouflage: bool | None = None) -> None:
    """Сохранить настройки защиты. Любой из strength/daily_dm_cap/radar/
    warm_paths/camouflage = None — не трогаем его (прежние вызовы работают)."""
    strength = strength if strength in CAREFUL_STRENGTH else None
    cap = None
    if daily_dm_cap is not None:
        try:
            cap = max(0, min(int(daily_dm_cap), DAILY_DM_CAP_MAX))
        except (TypeError, ValueError):
            cap = None
    radar_val = None if radar is None else bool(radar)
    warm_val = None if warm_paths is None else bool(warm_paths)
    camo_val = None if camouflage is None else bool(camouflage)
    await pool.execute(
        "INSERT INTO fleet_safety(owner_id, careful, careful_strength, daily_dm_cap, "
        "radar, warm_paths, camouflage, updated_at) "
        "VALUES($1,$2,$3,$4,COALESCE($7, TRUE),COALESCE($8, TRUE),COALESCE($9, TRUE),now()) "
        "ON CONFLICT (owner_id) DO UPDATE SET careful=EXCLUDED.careful, "
        "careful_strength=COALESCE($5, fleet_safety.careful_strength), "
        "daily_dm_cap=COALESCE($6, fleet_safety.daily_dm_cap), "
        "radar=COALESCE($7, fleet_safety.radar), "
        "warm_paths=COALESCE($8, fleet_safety.warm_paths), "
        "camouflage=COALESCE($9, fleet_safety.camouflage), updated_at=now()",
        int(owner_id), bool(careful), strength or "normal", cap or 0,
        strength, cap, radar_val, warm_val, camo_val)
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
    # Бережный режим и его сила — настройка владельца поверх автоматики.
    try:
        row = await pool.fetchrow(
            "SELECT careful, careful_strength FROM fleet_safety WHERE owner_id=$1",
            int(owner_id))
        if row and row["careful"]:
            mult = max(mult, careful_mult_for(row["careful_strength"]))
    except Exception as e:
        log.debug("fleet_governor: careful read failed owner=%s: %s", owner_id, e)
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
    p, storm, safety = await asyncio.gather(
        compute_pressure(pool, owner_id),
        anti_storm.current(pool, owner_id),
        safety_settings(pool, owner_id),
        return_exceptions=True,
    )
    if isinstance(safety, BaseException):
        safety = {"careful": False, "careful_strength": "normal",
                  "careful_mult": CAREFUL_MULT, "daily_dm_cap": 0}
    careful = bool(safety.get("careful"))
    careful_mult = float(safety.get("careful_mult", CAREFUL_MULT))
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
        mult = max(mult, careful_mult)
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
        "careful_strength": safety.get("careful_strength", "normal"),
        "daily_dm_cap": int(safety.get("daily_dm_cap", 0) or 0),
    }
    if careful and level == "green":
        out["explain"] = (f"Бережный режим: паузы между действиями ×{_mult_ru(careful_mult)} "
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
