"""Доля бесплатного ИИ для фоновых задач: остаток дня — клиентам и CRM.

21.12.2026 ИИ молчал во всех модулях: у Claude кончились средства, а
бесплатный дневной лимит Groq и Gemini к утру съедали фоновые задачи —
разогрев чатов флотом, выжимки, разметка. Клиенту, CRM и помощнику владельца
не оставалось ничего, хотя ключ Groq был живой. Владелец попросил бесплатное
решение, поэтому фон получает на бесплатных провайдерах свою дневную долю:
исчерпал — останавливается первым, а остаток лимита идёт людям.

Доля считается в запросах (llm_usage, строка «<провайдер>:bg»), по умолчанию
меньше половины бесплатного дня: Groq упирается в токены в сутки раньше, чем
в запросы, OpenRouter без пополнения даёт порядка 50 запросов в сутки на все
бесплатные модели. Переопределение — LLM_BG_DAILY_<ПРОВАЙДЕР> (число; 0 —
фон на этом провайдере не ходит вовсе). Из платных долю имеет только Claude
(PAID): по умолчанию доля ноль — фон в него не ходит; ферма — никогда.

Полоса внутри доли фона. 21–25.12.2026 ферма каналов (посты и реплики в своих
чатах, сотни ресурсов) к утру съедала всю долю фона, и выжимки CRM, тоже
фоновые, оставались без ИИ. Владелец 25.12 решил выделить ферме свою долю
поменьше: фермерский запрос проходит, только если есть место и в общей доле
фона, и в полосе фермы (строка «<провайдер>:bg:farm»). Переопределение —
LLM_BG_FARM_DAILY_<ПРОВАЙДЕР>.
"""
from __future__ import annotations

import logging
import os

log = logging.getLogger(__name__)

DEFAULT_CAPS = {"groq": 150, "gemini": 100, "openrouter": 15,
                "cloudflare": 150, "sambanova": 30,
                # Claude — платный. 23–27.12.2026 счёт Anthropic был пуст, а
                # фон, исчерпав бесплатные доли, каждый раз шёл в Claude: пока
                # деньги были, именно так их и съедали ферма и выжимки.
                # Владелец 27.12: «Я же говорил использовать бесплатные модели»
                # — фон в Claude не ходит. Разрешить небольшую долю —
                # LLM_BG_DAILY_ANTHROPIC в деплое (ферма всё равно ноль).
                "anthropic": 0}
# Платные провайдеры с долей фона: отказ звучит иначе — «бесплатного» здесь нет.
PAID = ("anthropic",)
# Полосы внутри доли фона: кому сколько из неё можно взять за день.
FARM = "farm"
LANE_CAPS = {FARM: {"groq": 50, "gemini": 30, "openrouter": 5,
                    "cloudflare": 60, "sambanova": 10, "anthropic": 0}}
_env = os.getenv  # quality-gate: allow-env — доля фона по провайдеру задаётся в деплое


def cap(provider: str, lane: str = "") -> int | None:
    """Дневная доля фона на провайдере (или полосы lane внутри неё); None — без
    доли (платный провайдер или неизвестная полоса)."""
    name = (provider or "").strip().lower()
    lane = (lane or "").strip().lower()
    if lane and lane not in LANE_CAPS:
        return None
    if lane and cap(name) is None:
        return None  # платный провайдер: полосы нет, как нет и общей доли
    var = f"LLM_BG_{lane.upper()}_DAILY_{name.upper()}" if lane else f"LLM_BG_DAILY_{name.upper()}"
    raw = (_env(var, "") or "").strip()
    if raw:
        try:
            return max(0, int(raw))
        except ValueError:
            log.warning("llm_share: %s не число — беру долю по умолчанию", var)
    return (LANE_CAPS[lane] if lane else DEFAULT_CAPS).get(name)


def _key(provider: str, lane: str = "") -> str:
    return f"{provider}:bg:{lane}" if lane else f"{provider}:bg"


def _pool():
    from services import llm_gate
    return llm_gate._STATE.get("pool")


async def used(provider: str, lane: str = "") -> int:
    pool = _pool()
    if pool is None:
        return 0
    row = await pool.fetchrow(
        "SELECT calls FROM llm_usage WHERE day=CURRENT_DATE AND provider=$1",
        _key(provider, lane))
    return int(row["calls"]) if row else 0


async def _has_room(provider: str, lane: str = "") -> bool:
    limit = cap(provider, lane)
    if limit is None:
        return True
    try:
        return await used(provider, lane) < limit
    except Exception:  # noqa: BLE001 - учёт недоступен: фон не держим, но говорим
        log.warning("llm_share: доля фона на %s не прочитана", _key(provider, lane), exc_info=True)
        return True


async def refusal(provider: str, lane: str = "") -> str | None:
    """Почему фоновой задаче (в полосе lane) сегодня нельзя звать провайдера;
    None — можно. Сперва общая доля фона, затем полоса."""
    name = (provider or "").strip().lower()
    paid = name in PAID
    if lane == FARM:
        # Farm consumes shared free quotas; unknown accounting is not permission.
        if paid:
            return REFUSED_FARM_PAID
        if name not in LANE_CAPS[FARM]:
            return REFUSED_FARM_UNMETERED
        try:
            pool = _pool()
            if pool is None:
                return REFUSED_FARM_ACCOUNTING
            for bucket in ("", FARM):
                limit = cap(name, bucket)
                if limit is None:
                    return REFUSED_FARM_UNMETERED
                row = await pool.fetchrow(
                    "SELECT calls FROM llm_usage WHERE day=CURRENT_DATE AND provider=$1",
                    _key(name, bucket))
                # A successful SELECT with no row is a known zero for this day.
                count = row["calls"] if row is not None else 0
                if type(count) is not int or count < 0:
                    return REFUSED_FARM_ACCOUNTING
                if count >= limit:
                    return REFUSED_LANE[FARM] if bucket else REFUSED
        except Exception:  # noqa: BLE001 - existing gateway throttles typed refusals
            return REFUSED_FARM_ACCOUNTING
        return None
    if not await _has_room(provider):
        return REFUSED_PAID if paid else REFUSED
    if lane and not await _has_room(provider, lane):
        return REFUSED_PAID if paid else REFUSED_LANE.get(lane, REFUSED)
    return None


async def room(provider: str, lane: str = "") -> bool:
    """Может ли фоновая задача (в полосе lane) ещё сегодня звать этого провайдера."""
    return await refusal(provider, lane) is None


async def note(provider: str, lane: str = "") -> None:
    """Учесть один фоновый запрос к бесплатному провайдеру (и в полосе lane)."""
    if cap(provider) is None:
        return
    from services import llm_gate
    await llm_gate.note_call(_key(provider), ok=True)
    if lane and cap(provider, lane) is not None:
        await llm_gate.note_call(_key(provider, lane), ok=True)


# ── Ровный шаг фермы ─────────────────────────────────────────────────────────
# 29.12.2026 ферма за один прогон слала около 150 запросов за несколько минут:
# Groq и OpenRouter вставали на паузу по минутному лимиту, доля Gemini
# кончалась, и из 155 постов текст ИИ получали 6. Владелец: «Растянуть».
# Дневная доля фермы делится на сутки: между запросами фермы не меньше
# 86400 / (сумма долей фермы у подключённых бесплатных провайдеров) секунд.
# Ранний запрос получает отказ без обращения наружу, а ферма переносит пост
# (через 45 минут) — так доля расходуется равномерно весь день.
# Переопределение шага — LLM_FARM_MIN_GAP_S (секунды; 0 — без шага).
FARM_PACE_FLOOR_S = 20.0
_FARM_PACE = {"next": 0.0}


def farm_gap_seconds(providers: list[str]) -> float:
    """Шаг между запросами фермы по долям подключённых провайдеров. ЧИСТАЯ
    (кроме чтения настройки)."""
    raw = (_env("LLM_FARM_MIN_GAP_S", "") or "").strip()
    if raw:
        try:
            return max(0.0, float(raw))
        except ValueError:
            log.warning("llm_share: LLM_FARM_MIN_GAP_S не число — шаг по долям")
    total = 0
    for name in dict.fromkeys((p or "").strip().lower() for p in providers):
        limit = cap(name, FARM)
        if limit:
            total += limit
    if total <= 0:
        return 0.0
    return max(FARM_PACE_FLOOR_S, 86400.0 / total)


def farm_pace_refusal(providers: list[str], *, now: float | None = None) -> str | None:
    """Можно ли ферме сделать запрос сейчас; None — можно, и шаг уже занят.
    Без await между проверкой и записью: параллельные прогоны фермы в одном
    процессе не проскочат в один и тот же шаг."""
    import time as _time
    now = _time.monotonic() if now is None else now
    gap = farm_gap_seconds(providers)
    if gap <= 0:
        return None
    if now < _FARM_PACE["next"]:
        return REFUSED_FARM_PACE
    _FARM_PACE["next"] = now + gap
    _FARM_PACE["slot"] = _FARM_PACE["next"]
    return None


def farm_pace_giveback(*, now: float | None = None) -> None:
    """Вернуть занятый шаг, если запрос фермы не дал текста.

    Шаг занимается до проверки лимитов и до обращения к модели. Отказ по доле,
    модель на паузе или пустой ответ раньше всё равно съедали целый шаг (около
    9 минут), и за сутки ферма получала меньше текстов, чем позволяла её доля:
    в проде 31.12–01.01 без текста оставалось 100–138 постов за прогон. Теперь
    неудача освобождает шаг; следующий запрос — не раньше чем через
    FARM_PACE_FLOOR_S, чтобы не долбить модель, стоящую на паузе. Шаг, который
    за это время занял другой запрос, не трогаем."""
    import time as _time
    now = _time.monotonic() if now is None else now
    slot = _FARM_PACE.get("slot")
    if slot is not None and _FARM_PACE["next"] == slot:
        _FARM_PACE["next"] = min(slot, now + FARM_PACE_FLOOR_S)
        _FARM_PACE["slot"] = None


REFUSED_FARM_PACE = "запросы фермы к ИИ растянуты на сутки — следующий позже"
REFUSED = "дневная доля бесплатного ИИ для фоновых задач исчерпана — остаток оставлен клиентам и CRM"
REFUSED_LANE = {
    FARM: "дневная доля бесплатного ИИ для фермы каналов исчерпана — остаток оставлен CRM и клиентам",
}
REFUSED_PAID = "дневная доля платного ИИ для фоновых задач исчерпана — деньги оставлены клиентам и CRM"
REFUSED_FARM_ACCOUNTING = "учёт дневной доли фермы недоступен — запрос не выполнен"
REFUSED_FARM_UNMETERED = "для провайдера не подтверждена дневная доля фермы — запрос не выполнен"
REFUSED_FARM_PAID = "ферма не использует платный провайдер — запрос не выполнен"
REFUSALS = (REFUSED, *REFUSED_LANE.values(), REFUSED_PAID, REFUSED_FARM_PACE,
            REFUSED_FARM_ACCOUNTING, REFUSED_FARM_UNMETERED, REFUSED_FARM_PAID)
