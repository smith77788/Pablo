"""Прогрев тяжёлых ленивых импортов в потоке, а не в цикле событий.

Прод-лог 17.12.2026: «Цикл событий стоит уже 2.1 с … держит:» — стек целиком
в importlib, anthropic/resources/beta/organization/... SDK грузит свои ресурсы
лениво, при первом обращении из запроса, и этот импорт шёл прямо в цикле
событий: на две секунды вставали бот, мини-апп и операции разом.

Здесь те же модули импортируются заранее в отдельном потоке. Импорт в потоке
безопасен: интерпретатор держит замок на модуль, и если запрос в цикле
потянется за тем же модулем в момент прогрева, он дождётся готового модуля,
а не начнёт грузить его второй раз. Сбой прогрева ничего не ломает — модуль
загрузится лениво, как раньше.
"""
from __future__ import annotations

import asyncio
import logging
import time

log = logging.getLogger(__name__)


def _touch_anthropic() -> None:
    import anthropic

    # Ресурсы SDK подгружаются при первом обращении к свойству клиента —
    # трогаем те же свойства, что трогает рабочий код. Ключ фиктивный:
    # клиент без запроса в сеть ничего не проверяет.
    client = anthropic.AsyncAnthropic(api_key="warmup")
    client.messages
    client.beta


def _touch_openai() -> None:
    import openai

    client = openai.AsyncOpenAI(api_key="warmup")
    client.chat.completions


# Ровно то, что рабочий код всё равно загрузит, — не весь пакет: полный обход
# подмодулей добавил бы ~90 МБ памяти ради кода, который не вызывается.
_TARGETS = (("anthropic", _touch_anthropic), ("openai", _touch_openai))


async def warm() -> None:
    for name, touch in _TARGETS:
        started = time.monotonic()
        try:
            await asyncio.to_thread(touch)
        except Exception as exc:  # noqa: BLE001 — пакета нет в этом окружении
            log.info("import_warmup: %s не прогрет (%s)", name, type(exc).__name__)
            continue
        log.info("import_warmup: %s прогрет за %.1f с (в потоке)",
                 name, time.monotonic() - started)
