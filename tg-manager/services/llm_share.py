"""Служебные идентификаторы полос и правила учёта ИИ. FARM используется
планировщиком ресурсов, метки отказа — шлюзом. Это не разрешение на вывод
данных: произвольные входы блокируются до выбора провайдера, внешняя
обработка не подключена. Не использовать учёт как путь отправки запросов.

Доля бесплатного ИИ для фоновых задач: остаток дня — клиентам и CRM.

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
фон на этом провайдере не ходит вовсе). Платные провайдеры доли не имеют.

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

DEFAULT_CAPS = {"groq": 150, "gemini": 100, "openrouter": 15}
# Полосы внутри доли фона: кому сколько из неё можно взять за день.
FARM = "farm"
LANE_CAPS = {FARM: {"groq": 50, "gemini": 30, "openrouter": 5}}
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
    if not await _has_room(provider):
        return REFUSED
    if lane and not await _has_room(provider, lane):
        return REFUSED_LANE.get(lane, REFUSED)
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


REFUSED = "дневная доля бесплатного ИИ для фоновых задач исчерпана — остаток оставлен клиентам и CRM"
REFUSED_LANE = {
    FARM: "дневная доля бесплатного ИИ для фермы каналов исчерпана — остаток оставлен CRM и клиентам",
}
REFUSALS = (REFUSED, *REFUSED_LANE.values())
