"""Проверка самохостинг-модели (Ollama / llama.cpp) для статуса провайдеров.

Провайдер ``ollama`` в Infragram подключается наугад: адрес из ``OLLAMA_BASE_URL``
и список моделей из ``OLLAMA_MODELS``, без единой проверки, что сервер жив и
модель на нём есть. Когда «свой ИИ» на Railway лежит, не слушает наружу или
модель не загружена, шлюз просто молча уходит на следующего провайдера, а
владелец видит «ИИ не отвечает» без причины.

Этот модуль — русская обёртка над инфраструктурной проверкой из Decepticon
(``third_party/decepticon/ollama_probe.py``, Apache-2.0, см.
``third_party/decepticon-NOTICE.md``). Он переводит машинный ``code`` проверки в
короткую причину по-русски для владельца и запускает блокирующие сетевые вызовы
в отдельном потоке, чтобы не держать цикл бота.

Наружу (владельцу) идут только русские строки отсюда; английские подсказки
проверки остаются в логах.
"""

from __future__ import annotations

import asyncio
import logging

from third_party.decepticon import ollama_probe as _probe

log = logging.getLogger(__name__)

# Плейсхолдер, которым ai_providers заполняет ключ локального Ollama (сервер его
# не проверяет). Как Bearer его слать не нужно — только настоящий ключ
# (llama.cpp с OLLAMA_API_KEY).
_PLACEHOLDER_KEY = "ollama"

# Машинный код проверки → короткая причина по-русски. Пустая строка — успех,
# показывать владельцу нечего. Коды из third_party/decepticon/ollama_probe.py.
_REASONS_RU: dict[str, str] = {
    "": "",
    "empty_base": "адрес модели не задан",
    "loopback": ("адрес ведёт на localhost самого контейнера — укажите адрес, "
                 "доступный снаружи (приватный адрес Railway или host.docker.internal)"),
    "refused": ("сервер модели не принимает соединение — скорее всего слушает "
                "только 127.0.0.1 (запустите с OLLAMA_HOST=0.0.0.0)"),
    "dns": "не удаётся разрешить имя хоста модели",
    "timeout": "модель не ответила вовремя",
    "unreachable": "нет связи с сервером модели",
    "http_error": "сервер модели ответил ошибкой",
    "auth": "ключ модели не принят (401/403)",
    "not_pulled": "модель не загружена на сервере (нужен pull модели)",
    "bad_json": "сервер модели вернул неожиданный ответ",
    # Успех, но с заметкой: модель годится для чата, инструментов у неё нет.
    "no_tools": "",
    "no_capabilities": "",
}


def reason_ru(code: str) -> str:
    """Причина сбоя по-русски для машинного ``code``. Пустая строка — успех.

    Неизвестный код не теряем: показываем сам код, чтобы владелец мог сообщить
    его, а не видел пустоту."""
    if code in _REASONS_RU:
        return _REASONS_RU[code]
    return f"сервер модели: {code}"


def _auth_token(api_key: str) -> str | None:
    """Bearer-ключ для проверки: настоящий ключ шлём, плейсхолдер — нет."""
    key = (api_key or "").strip()
    if not key or key == _PLACEHOLDER_KEY:
        return None
    return key


def _check_sync(base_url: str, model: str, auth_token: str | None,
                reach_timeout: float, show_timeout: float) -> _probe.ProbeResult:
    """Доступность, затем — есть ли модель на хосте. Блокирующая, для to_thread.

    Возвращает решающий ProbeResult: сбой доступности — его и возвращаем; иначе
    результат проверки модели (её отсутствие — сбой, отсутствие инструментов —
    успех, модель для чата годится)."""
    native = _probe._native_api_base(base_url)
    reach = _probe.reachability(native, timeout=reach_timeout, auth_token=auth_token)
    if not reach.ok or not (model or "").strip():
        return reach
    return _probe.tool_capability(native, model, timeout=show_timeout, auth_token=auth_token)


async def check_self_hosted(base_url: str, model: str = "", *, api_key: str = "",
                            reach_timeout: float = 3.0,
                            show_timeout: float = 6.0) -> tuple[bool, str]:
    """(ok, причина) для самохостинг-эндпоинта. Никогда не бросает.

    ok=True — сервер доступен и, если задана модель, она на нём есть (даже без
    поддержки инструментов: для чата годится). Причина по-русски непуста только
    при ok=False."""
    try:
        result = await asyncio.to_thread(
            _check_sync, base_url, model, _auth_token(api_key),
            reach_timeout, show_timeout)
    except Exception as exc:  # noqa: BLE001 - проверка не должна ронять статус
        log.warning("ollama_probe: проверка сорвалась: %s", type(exc).__name__)
        return False, "не удалось проверить сервер модели"
    if result.message:
        # Английская подсказка — в лог оператору, владельцу её не показываем.
        log.info("ollama_probe[%s]: %s", result.code or "ok", result.message)
    return result.ok, reason_ru(result.code) if not result.ok else ""


__all__ = ["check_self_hosted", "reason_ru"]
