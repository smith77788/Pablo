"""Brotli для мини-аппа: страница и скрипты экранов на четверть легче gzip.

Зачем. Первое открытие мини-аппа по мобильной сети упирается в байты: до
первого экрана браузер тянет страницу (420 КБ в gzip) и скрипты экранов
(~200 КБ). Замер 09.11.2026 (Playwright, 3G 1,6 Мбит/с, CPU 4x): 4,1 с до
готовой главной, из них ~3 с — сеть. Brotli на максимальном качестве жмёт ту
же страницу в 299 КБ вместо 420 КБ, скрипты — в 172 КБ вместо 205 КБ.
Android WebView и iOS WKWebView принимают `br` по HTTPS.

Цена. Качество 11 стоит ~3,6 с CPU на страницу. Поэтому сжатие идёт ОДИН раз
на версию файла, в фоновом потоке (brotli отпускает GIL — цикл событий при
этом не стоит, замер: задержка цикла 10 мс), а пока оно не готово, отдаётся
gzip. То есть после деплоя первые открытия получают gzip, как раньше, а
следующие — brotli.

Нет пакета `brotli` — всё молча остаётся на gzip.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Hashable

log = logging.getLogger(__name__)

try:  # pragma: no cover - зависит от окружения
    import brotli as _brotli
except Exception:  # noqa: BLE001
    _brotli = None

QUALITY = 11

# Сжатое тело по имени файла: имя → (версия, байты). Одна версия на имя:
# деплой с новой версией вытесняет старую, кэш не растёт.
_br_cache: dict[str, tuple[Hashable, bytes]] = {}
# Сжатия, которые уже идут: не запускать одно и то же дважды.
_br_pending: set[tuple[str, Hashable]] = set()
# Ссылки на фоновые задачи, чтобы их не собрал сборщик мусора на полпути.
_br_tasks: set[asyncio.Task] = set()


def available() -> bool:
    return _brotli is not None


def accepts(accept_encoding: str | None) -> bool:
    """Explicit Brotli support."""
    return accepts_coding(accept_encoding, "br")


def accepts_coding(accept_encoding: str | None, coding: str) -> bool:
    """Match an explicit case-insensitive coding and positive quality.

    Keep this static-serving policy conservative: a wildcard does not opt a
    client into a particular compressor, and a conflicting duplicate refusal
    must not accidentally opt it in.
    """
    accepted = False
    for part in (accept_encoding or "").lower().split(","):
        token, *params = part.split(";")
        if token.strip() != coding:
            continue
        for param in params:
            name, sep, value = param.strip().partition("=")
            if name.strip() != "q":
                continue
            try:
                if not sep or not 0.0 < float(value.strip()) <= 1.0:
                    return False
            except ValueError:
                return False
        accepted = True
    return accepted


def get_or_schedule(name: str, version: Hashable,
                    make_bytes: Callable[[], bytes]) -> bytes | None:
    """Готовое brotli-тело этой версии — или None и запуск сжатия в фоне.

    ``make_bytes`` зовётся только при запуске сжатия и в потоке, вне цикла
    событий: распаковка тела ассета на нём держала бы весь процесс. Сбой сжатия не ломает ответ: вызывающий отдаёт
    gzip.
    """
    if _brotli is None:
        return None
    hit = _br_cache.get(name)
    if hit is not None and hit[0] == version:
        return hit[1]
    job = (name, version)
    if job in _br_pending:
        return None
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    _br_pending.add(job)

    def _make_and_compress() -> bytes:
        # make_bytes тоже в потоке: на проде (16.12.2026) это была распаковка
        # gzip-тела ассета прямо в цикле событий, и после выкладки, когда
        # мини-апп разом тянет десятки скриптов, цикл стоял 2,3 с — вместе с
        # ботом и всеми экранами.
        return _brotli.compress(make_bytes(), quality=QUALITY)

    async def _run() -> None:
        try:
            body = await asyncio.to_thread(_make_and_compress)
            _br_cache[name] = (version, body)
        except Exception:
            log.warning("miniapp_brotli: сжатие %s не удалось, остаётся gzip",
                        name, exc_info=True)
        finally:
            _br_pending.discard(job)

    task = loop.create_task(_run())
    _br_tasks.add(task)
    task.add_done_callback(_br_tasks.discard)
    return None
