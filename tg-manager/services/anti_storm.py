"""Anti-Storm — защита флота от волны банов (внутренний шторм модерации).

Губернатор (`fleet_governor`) плавно замедляет темп по ДАВЛЕНИЮ флота. Но
давление — величина инерционная: оно растёт постепенно. Внезапную ВОЛНУ банов
(Telegram прокатил чистку по целому классу аккаунтов за минуты) оно замечает
поздно — когда флот уже выкосило.

Anti-Storm — быстрый событийный предохранитель поверх губернатора: он срабатывает
ровно в момент банов (хук `_on_account_banned`), считает, сколько РАЗНЫХ
аккаунтов получили критическое ограничение за короткое окно, и при всплеске
переводит весь флот в «глубокий сон» — резкий клэмп темпа на фиксированное время.
Логика: лучше переждать волну, имитируя массовое отключение интернета, чем
продолжать жечь аккаунты в шторм.

Здесь только чистый классификатор шторма (его и проверяют тесты); чтение флота и
арминг состояния — тонкие обёртки поверх organism_state и restriction_events.

Осознанные рамки, чтобы не выключать флот зря:
* шторм объявляется по числу РАЗНЫХ пострадавших аккаунтов, а не событий (один
  аккаунт с пятью ограничениями — не волна);
* на маленьком флоте (<10) срабатывает только абсолютный порог, не доля —
  иначе два бана из трёх ложно читались бы как «10%+ шторм»;
* сон держится фиксированное окно после ПОСЛЕДНЕГО события и сам истекает —
  никакого ручного снятия, чтобы забытый флаг не заморозил флот навсегда.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

log = logging.getLogger(__name__)


def _note_write_cancelled(where: str, ctx: str, lost: str) -> None:
    """Отмена съела защитную запись. Разбор и счётчик — у общей двери.

    Писатели защиты ловят `except Exception`, а `asyncio.CancelledError` с
    Python 3.8 не `Exception`: отмена проходила сквозь них без следа, и слепы
    они оказывались ровно к нашим собственным остановкам (деплой, передача
    очереди другому процессу). Отмену вызывающий обязан пробросить сразу
    после этого вызова.
    """
    try:
        from services import metrics as _m

        _m.note_write_cancelled(__name__, where, ctx, lost)
    except Exception:
        pass

# Окно наблюдения за волной (минуты): сколько назад смотрим на критические баны.
WINDOW_MIN = 30
# Пороги по числу РАЗНЫХ пострадавших аккаунтов в окне.
WATCH_ABS = 3           # настороже: темп вдвое
STORM_ABS = 5           # шторм: глубокий сон
# Либо доля флота (только если флот достаточно большой — см. MIN_FLEET_FOR_SHARE).
STORM_SHARE = 0.10
MIN_FLEET_FOR_SHARE = 10
# Множители темпа.
WATCH_MULT = 2.0
DEEP_SLEEP_MULT = 12.0
# Сколько держать «сон» после последнего критического события (минуты).
HOLD_MIN = 30

_STATE_KEY = "anti_storm"

CALM = "calm"
WATCH = "watch"
STORM = "storm"


def _now(now: datetime | None = None) -> datetime:
    return now or datetime.now(timezone.utc)


def _aware(dt) -> datetime | None:
    """Привести к timezone-aware datetime. Принимает и datetime, и ISO-строку
    (в organism_state время лежит строкой — build_state пишет .isoformat())."""
    if dt is None:
        return None
    if isinstance(dt, str):
        try:
            dt = datetime.fromisoformat(dt)
        except (ValueError, TypeError):
            return None
    if not isinstance(dt, datetime):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def classify(distinct_hit: int, fleet_size: int) -> dict:
    """Число РАЗНЫХ пострадавших аккаунтов за окно + размер флота → уровень.

    Возвращает {"level", "mult"}. Чистая функция — сердце решения.
    """
    hit = max(0, int(distinct_hit or 0))
    fleet = max(0, int(fleet_size or 0))
    share = (hit / fleet) if fleet else 0.0

    storm = hit >= STORM_ABS or (fleet >= MIN_FLEET_FOR_SHARE and share >= STORM_SHARE)
    if storm:
        return {"level": STORM, "mult": DEEP_SLEEP_MULT}
    if hit >= WATCH_ABS:
        return {"level": WATCH, "mult": WATCH_MULT}
    return {"level": CALM, "mult": 1.0}


def active_multiplier(state: dict | None, *, now: datetime | None = None) -> float:
    """Множитель темпа из АРМИРОВАННОГО состояния, если оно ещё активно.

    Истёкшее (now >= until) состояние = сон закончился → 1.0. Так забытый флаг
    не морозит флот: срок истекает сам.
    """
    if not state:
        return 1.0
    until = _aware(state.get("until"))
    if until is None or _now(now) >= until:
        return 1.0
    try:
        return max(1.0, float(state.get("mult") or 1.0))
    except (TypeError, ValueError):
        return 1.0


def build_state(decision: dict, *, now: datetime | None = None) -> dict | None:
    """Решение классификатора → состояние для записи, либо None если штиль
    (штиль не арминга требует, а снятия — это делает вызывающий)."""
    if decision.get("level") == CALM:
        return None
    now = _now(now)
    return {
        "level": decision["level"],
        "mult": float(decision["mult"]),
        "detected_at": now.isoformat(),
        "until": (now + timedelta(minutes=HOLD_MIN)).isoformat(),
    }


# ── Обёртки над БД (тонкие; логика — выше) ─────────────────────────────────

async def _distinct_hit(pool, owner_id: int) -> int:
    """Сколько РАЗНЫХ аккаунтов владельца получили критическое ограничение за
    окно. Критическое = severity='critical' или бан/блок/деактивация по типу."""
    try:
        val = await pool.fetchval(
            "SELECT COUNT(DISTINCT account_id) FROM restriction_events "
            "WHERE owner_id=$1 AND account_id IS NOT NULL "
            "AND created_at > now() - ($2 || ' minutes')::interval "
            "AND (severity='critical' OR event_type ILIKE ANY($3::text[]))",
            owner_id, str(WINDOW_MIN),
            ["%ban%", "%block%", "%deactiv%", "%account_restricted%"])
        return int(val or 0)
    except Exception:
        log.debug("anti_storm: distinct_hit failed owner=%s", owner_id, exc_info=True)
        return 0


async def _fleet_size(pool, owner_id: int) -> int:
    try:
        val = await pool.fetchval(
            "SELECT COUNT(*) FROM tg_accounts WHERE owner_id=$1 AND is_active=TRUE",
            owner_id)
        return int(val or 0)
    except Exception:
        return 0


async def current(pool, owner_id: int) -> dict:
    """Текущее состояние шторма для UI/губернатора: {level, mult, until}.
    Истёкшее возвращается как calm."""
    from services.organism import spine
    try:
        st = await spine.state_get(pool, owner_id, _STATE_KEY, None)
    except Exception:
        st = None
    mult = active_multiplier(st)
    if mult <= 1.0:
        return {"level": CALM, "mult": 1.0, "until": None}
    return {"level": st.get("level"), "mult": mult, "until": st.get("until")}


async def check_and_arm(pool, owner_id: int, *, bot=None) -> dict:
    """Оценить волну и, если шторм/настороже, армировать состояние. Возвращает
    актуальное {level, mult}. Fail-open — сбой не мешает вызывающему.

    Вызывается из хука бана: срабатывает ровно тогда, когда баны идут.
    """
    if not owner_id:
        return {"level": CALM, "mult": 1.0}
    hit = await _distinct_hit(pool, owner_id)
    fleet = await _fleet_size(pool, owner_id)
    decision = classify(hit, fleet)
    if decision["level"] == CALM:
        return decision
    state = build_state(decision)
    from services.organism import spine
    # Был ли шторм уже активен ДО этого события — чтобы не слать владельцу
    # «волна банов» на каждый бан в течение уже объявленного шторма.
    storm_was_active = False
    armed = False
    read_ok = True
    try:
        # Не понижаем уже армированный шторм до watch и не сбрасываем срок назад:
        # берём более сильный уровень и более поздний until.
        prev = await spine.state_get(pool, owner_id, _STATE_KEY, None)
        if prev and active_multiplier(prev) > 1.0:
            storm_was_active = prev.get("level") == STORM
        if prev and active_multiplier(prev) >= state["mult"]:
            prev_until = _aware(prev.get("until"))
            new_until = _aware(state.get("until"))
            if prev_until and new_until and prev_until > new_until:
                state["until"] = prev["until"]
                state["mult"] = max(state["mult"], float(prev.get("mult") or 1.0))
                state["level"] = prev.get("level", state["level"])
    except Exception:
        # Прежнее состояние не прочитано. Раньше этот сбой отменял армирование
        # ЦЕЛИКОМ — волна банов шла, а флот оставался в полном темпе из-за
        # неудачного чтения. Писать вслепую тоже нельзя: своим `watch` можно
        # затереть уже объявленный шторм, то есть ОСЛАБИТЬ защиту. Поэтому
        # правило: на непрочитанном состоянии армируем только самый сильный
        # уровень (шторм), который ничего слабее собой не заменит.
        read_ok = False
        log.warning("anti_storm: прежнее состояние не прочитано owner=%s — "
                    "армируем только шторм", owner_id, exc_info=True)

    if read_ok or decision["level"] == STORM:
        try:
            await spine.state_set(pool, owner_id, _STATE_KEY, state)
            armed = True
        except asyncio.CancelledError:
            _note_write_cancelled(
                "anti_storm_arm", f"[owner={owner_id}]",
                "защита от волны банов не включилась — флот остался в полном "
                "темпе")
            raise
        except Exception:
            # ЭТО и есть защита: без записи никакого замедления нет, флот
            # продолжает работать в полном темпе ровно в те минуты, когда
            # Telegram чистит аккаунты. `log.debug` такую потерю прятал, а
            # владельцу при этом уходило «флот переведён в глубокий сон» —
            # обещание, которого никто не выполнил.
            log.error("anti_storm: защита не включилась owner=%s — состояние не "
                      "записано", owner_id, exc_info=True)
            try:
                from services import metrics as _m

                _m.inc("infragram_anti_storm_arm_write_failures_total", {})
            except Exception:
                pass

    if armed:
        try:
            await spine.emit(pool, owner_id, "anti_storm_" + decision["level"],
                             {"hit": hit, "fleet": fleet, "mult": decision["mult"]})
        except Exception:
            log.warning("anti_storm: событие шины не ушло owner=%s", owner_id)
    # Сбросить кэш губернатора, чтобы клэмп применился сейчас, а не через TTL.
    try:
        from services import fleet_governor
        fleet_governor.invalidate(owner_id)
    except Exception:
        pass
    if bot is not None and decision["level"] == STORM and not storm_was_active:
        # Текст зависит от того, ВКЛЮЧИЛАСЬ ли защита. Обещание «переведён в
        # глубокий сон» при незаписанном состоянии — ложь в самую опасную
        # минуту: владелец прочитает, что всё под контролем, и не остановит
        # работу сам.
        if armed:
            _text = (
                "🌩 <b>Anti-Storm: волна банов</b>\n"
                f"За {WINDOW_MIN} мин критические ограничения получили {hit} "
                f"аккаунтов. Флот переведён в глубокий сон (темп ×{int(DEEP_SLEEP_MULT)}) "
                f"на {HOLD_MIN} мин — переждём чистку, чтобы не жечь остальные."
            )
        else:
            _text = (
                "🌩 <b>Anti-Storm: волна банов, защита НЕ включилась</b>\n"
                f"За {WINDOW_MIN} мин критические ограничения получили {hit} "
                "аккаунтов, но автоматическое замедление не записалось — флот "
                "продолжает работать в полном темпе.\n"
                "Остановите массовые операции вручную, иначе чистка заберёт и "
                "остальные аккаунты."
            )
        try:
            from database import db as _db
            # Уровень «нужно действие»: волна банов не ждёт утра.
            # Замедление включилось и снимется само — только лента. В Telegram
            # идёт лишь случай, когда замедление не записалось.
            if not await _db.notify_if_enabled(pool, bot, owner_id, "restriction",
                                               _text, dedup_key=f"anti_storm:{bool(armed)}",
                                               miniapp_feed_only=bool(armed)):
                raise RuntimeError("не доставлено")
        except Exception:
            log.warning("anti_storm: не удалось предупредить владельца owner=%s",
                        owner_id)
    return decision
