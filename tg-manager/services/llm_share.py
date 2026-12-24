"""СТАТУС: НЕ ПОДКЛЮЧЁН. Внешняя обработка произвольных данных
запрещена до появления проверенной изолированной локальной модели.
Сохранены лишь прежние чистые правила и учёт для совместимости тестов;
не подключать обратно как путь отправки запросов.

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
"""
from __future__ import annotations

import logging
import os

log = logging.getLogger(__name__)

DEFAULT_CAPS = {"groq": 150, "gemini": 100, "openrouter": 15}
_env = os.getenv  # quality-gate: allow-env — доля фона по провайдеру задаётся в деплое


def cap(provider: str) -> int | None:
    """Дневная доля фона на провайдере; None — без доли (платный провайдер)."""
    name = (provider or "").strip().lower()
    raw = (_env(f"LLM_BG_DAILY_{name.upper()}", "") or "").strip()
    if raw:
        try:
            return max(0, int(raw))
        except ValueError:
            log.warning("llm_share: LLM_BG_DAILY_%s не число — беру долю по умолчанию",
                        name.upper())
    return DEFAULT_CAPS.get(name)


def _pool():
    from services import llm_gate
    return llm_gate._STATE.get("pool")


async def used(provider: str) -> int:
    pool = _pool()
    if pool is None:
        return 0
    row = await pool.fetchrow(
        "SELECT calls FROM llm_usage WHERE day=CURRENT_DATE AND provider=$1",
        f"{provider}:bg")
    return int(row["calls"]) if row else 0


async def room(provider: str) -> bool:
    """Может ли фоновая задача ещё сегодня звать этого провайдера."""
    limit = cap(provider)
    if limit is None:
        return True
    try:
        return await used(provider) < limit
    except Exception:  # noqa: BLE001 - учёт недоступен: фон не держим, но говорим
        log.warning("llm_share: доля фона на %s не прочитана", provider, exc_info=True)
        return True


async def note(provider: str) -> None:
    """Учесть один фоновый запрос к бесплатному провайдеру."""
    if cap(provider) is None:
        return
    from services import llm_gate
    await llm_gate.note_call(f"{provider}:bg", ok=True)


REFUSED = "дневная доля бесплатного ИИ для фоновых задач исчерпана — остаток оставлен клиентам и CRM"
