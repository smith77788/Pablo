"""Сторож связи с Telegram на каждом запросе аккаунта.

Почему операции падали с «связь с Telegram оборвалась (TimeoutError)».
Прокси (или сеть до него) иногда молча теряет соединение: сокет остаётся
«открытым», ничего не приходит и ничего не сообщает об ошибке. Telethon
замечает это только своим пингом раз в минуту — после ДВУХ пропущенных
пингов, то есть через 60–120 секунд. Все запросы аккаунта за это время
висят до таймаута вызывающего (инвайт — 15 с, операции — 45 с) и падают.

Что делает сторож. Пока запрос ждёт ответа, он смотрит, приходило ли по
подключению хоть что-нибудь. Тишина дольше `TG_LINK_PROBE_SEC` (4 с) —
отправляется лёгкий пинг. Пришёл ответ — подключение живое, запрос просто
медленный, ждём дальше. Ответа нет за `TG_LINK_PONG_SEC` (4 с) — подключение
мёртвое: Telethon переподключается тем же транспортом (тот же прокси, тот же
ключ, IP не меняется, AUTH_KEY_DUPLICATED не грозит) и сам отправляет
висящие запросы заново. Вызывающий получает обычный ответ, а не ошибку.

Повторная отправка безопасна: сообщения, медиа и пересылки несут random_id,
и Telegram дубли отбрасывает; приглашение уже приглашённого — пустая
операция. То же самое Telethon делает при любом явном обрыве — сторож лишь
замечает обрыв за секунды, а не за минуту.

Если переподключиться не удалось, Telethon закрывает клиента с ошибкой
связи: дальше работают прежние механизмы (повтор подключения в
`connect_client`, снятие мёртвого общего подключения в shared_sessions).
"""
from __future__ import annotations

import asyncio
import logging
import random
import time
from typing import Any, Callable

log = logging.getLogger(__name__)


def _env(name: str, default: float, lo: float, hi: float) -> float:
    from services.shared_sessions import _env_float
    return _env_float(name, default, lo, hi)


def probe_after_s() -> float:
    """Сколько тишины на подключении терпим до пинга (0 — сторож выключен)."""
    v = _env("TG_LINK_PROBE_SEC", 4.0, 0.0, 60.0)
    return v if v >= 0.5 else 0.0


def pong_timeout_s() -> float:
    """Сколько ждём ответа на пинг, прежде чем счесть подключение мёртвым."""
    return _env("TG_LINK_PONG_SEC", 4.0, 0.5, 30.0)


# Не больше стольких переподключений на один запрос: если и после них ответа
# нет, решает таймаут вызывающего, а не бесконечные круги.
MAX_RECONNECTS_PER_REQUEST = 2


def _metric(result: str, transport: str) -> None:
    try:
        from services import metrics as _m
        _m.inc("infragram_tg_link_probe_total",
               {"result": result, "transport": transport or "?"})
    except Exception:
        pass


class _LinkState:
    __slots__ = ("last_rx", "probe", "reconnects")

    def __init__(self) -> None:
        # Когда по подключению последний раз что-то пришло (ответ или ошибка
        # Telegram — это тоже ответ).
        self.last_rx = time.monotonic()
        # Пинг в полёте: одновременные запросы ждут один и тот же пинг.
        self.probe: "asyncio.Future | None" = None
        self.reconnects = 0


def _ping_request():
    try:
        from telethon.tl.functions import PingRequest
    except Exception:  # pragma: no cover - telethon в проде есть всегда
        return None
    return PingRequest(ping_id=random.randint(-(2 ** 63), 2 ** 63 - 1))


def _can_watch(sender) -> bool:
    return (callable(getattr(sender, "send", None))
            and callable(getattr(sender, "_start_reconnect", None)))


def _reconnecting(sender) -> bool:
    return bool(getattr(sender, "_reconnecting", False))


async def _probe(sender, state: _LinkState) -> bool:
    """True — подключение отвечает. Один пинг на подключение за раз."""
    if state.probe is not None and not state.probe.done():
        return await asyncio.shield(state.probe)
    loop = asyncio.get_running_loop()
    state.probe = loop.create_future()
    alive = False
    decided = False
    try:
        req = _ping_request()
        if req is None:
            alive = decided = True  # проверить нечем — считаем живым, как раньше
            return alive
        try:
            fut = sender.send(req)
            await asyncio.wait_for(asyncio.shield(fut), timeout=pong_timeout_s())
            alive = True
        except asyncio.TimeoutError:
            # Цикл событий мог сам простоять (тяжёлая синхронная работа):
            # ответ уже лежит, просто его не успели разобрать.
            await asyncio.sleep(0)
            alive = bool(getattr(fut, "done", lambda: False)()
                         and not fut.cancelled() and fut.exception() is None)
        except (ConnectionError, OSError):
            alive = False
        except Exception:
            # Ответ Telegram с ошибкой — тоже ответ: подключение живо.
            alive = True
        decided = True
        if alive:
            state.last_rx = time.monotonic()
        return alive
    finally:
        # Пинг прервали (отмена вызывающего) — о подключении ничего не
        # узнали; ждущим отвечаем «живо», чтобы не переподключаться зря.
        if not state.probe.done():
            state.probe.set_result(alive if decided else True)


def install(client, *, account_id: Any = None,
            on_dead: "Callable[[], None] | None" = None):
    """Поставить сторож на `client._call` (до остальных обёрток)."""
    orig = getattr(client, "_call", None)
    if orig is None or getattr(client, "_infragram_link_watch", False):
        return client
    state = _LinkState()

    def _where() -> str:
        try:
            from services.account_manager import link_label
            return link_label(client, {"id": account_id}, None)
        except Exception:
            return f"acc={account_id}"

    def _transport() -> str:
        return str(getattr(client, "_infragram_transport", None) or "?")

    async def _call(sender, request, *a, **k):
        window = probe_after_s()
        if window <= 0 or not _can_watch(sender):
            return await orig(sender, request, *a, **k)
        task = asyncio.ensure_future(orig(sender, request, *a, **k))
        started = time.monotonic()
        reconnected = 0
        try:
            while True:
                done, _ = await asyncio.wait({task}, timeout=window)
                if done:
                    break
                if time.monotonic() - state.last_rx < window or _reconnecting(sender):
                    continue  # подключение что-то получало или уже чинится
                if await _probe(sender, state):
                    _metric("alive", _transport())
                    continue  # запрос просто медленный
                if task.done():
                    break
                if reconnected >= MAX_RECONNECTS_PER_REQUEST:
                    continue  # дальше решает таймаут вызывающего
                reconnected += 1
                state.reconnects += 1
                names = ",".join(type(r).__name__ for r in (
                    request if isinstance(request, (list, tuple)) else [request]))
                log.warning(
                    "Связь с Telegram: %s — подключение молчит %.0fс (запрос %s), "
                    "переподключаемся тем же транспортом, запрос будет отправлен заново",
                    _where(), time.monotonic() - started, names[:80] or "?")
                _metric("dead", _transport())
                if on_dead is not None:
                    try:
                        on_dead()
                    except Exception:
                        log.debug("tg_link_watchdog: on_dead", exc_info=True)
                try:
                    sender._start_reconnect(None)
                except Exception:
                    log.debug("tg_link_watchdog: переподключение не запустилось",
                              exc_info=True)
        except asyncio.CancelledError:
            task.cancel()
            raise
        try:
            res = task.result()
        except (ConnectionError, OSError, asyncio.TimeoutError):
            raise
        except BaseException:
            state.last_rx = time.monotonic()  # ошибка Telegram — тоже ответ
            raise
        state.last_rx = time.monotonic()
        if reconnected:
            log.info("Связь с Telegram восстановлена на ходу: %s — запрос выполнен "
                     "после переподключения", _where())
            _metric("recovered", _transport())
        return res

    try:
        client._call = _call
        client._infragram_link_watch = True
    except Exception:
        log.debug("tg_link_watchdog: клиент не принял сторож", exc_info=True)
    return client
