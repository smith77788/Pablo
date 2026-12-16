"""«Связь с Telegram оборвалась (TimeoutError)» на нескольких аккаунтах сразу.

ЧТО БЫЛО. Две причины в общем слое подключения, обе — для всех операций, а не
только инвайта.

1. Общее подключение аккаунта (services/shared_sessions, включено по умолчанию
   с 21.11.2026) отдавалось следующему держателю, пока Telethon считал себя
   подключённым. А `is_connected()` у Telethon означает лишь «disconnect не
   звали»: полуоткрытый сокет через умерший прокси подключённым и остаётся.
   Запрос в такой сокет не возвращается никогда, вызывающий получает
   TimeoutError от своего `asyncio.wait_for`, отпускает клиента — и следующая
   операция на этом аккаунте получает ТО ЖЕ мёртвое подключение. Так одно
   моргание прокси превращалось в серию TimeoutError у постинга, аналитики,
   управления ботами и инвайта, пока последний держатель не отпустит аккаунт.

2. Подключение (`connect_client`) не повторялось после сетевого сбоя для
   назначенного прокси и прямого выхода: внешний потолок 30с равен таймауту
   одной попытки Telethon, поэтому и собственный повтор Telethon не успевал
   начаться. Одно медленное рукопожатие с прокси = ошибка операции.

ТЕПЕРЬ. Запрос, не получивший ответа за `stall_s()`, при том что всё
подключение за это время не получило ни одного ответа, признаёт подключение
зависшим: оно снимается с хаба и закрывается, висящие на нём запросы получают
ConnectionError (а не отмену), следующий держатель строит новое. Подключение
после сетевого сбоя повторяется тем же транспортом с паузами, а в логе видно
аккаунт, действие, транспорт, прокси (без логина/пароля) и номер попытки.
"""
from __future__ import annotations

import asyncio
import logging

import pytest

from services import account_manager as am
from services import shared_sessions as ss


# ── общее подключение: полуоткрытый сокет ───────────────────────────────────

class GetHistoryRequest:
    """Обычный читающий запрос: по имени типа пейсер считает его не «exempt»."""


class _Sender:
    """Как MTProtoSender Telethon: висящие запросы ждут ответа в pending,
    `_disconnect(error)` проваливает их этой ошибкой."""

    def __init__(self, owner):
        self.owner = owner
        self.pending: list[asyncio.Future] = []

    async def _disconnect(self, error=None):
        self.owner.connected = False
        for f in self.pending:
            if not f.done():
                if error is not None:
                    f.set_exception(error)
                else:
                    f.cancel()
        self.pending.clear()


class LinkClient:
    def __init__(self):
        self.connected = True
        self.dead = False          # сокет полуоткрыт: запросы не возвращаются
        self.hang_once = 0         # столько следующих запросов повиснет
        self._sender = _Sender(self)
        self.disconnects = 0

    def is_connected(self):
        return self.connected

    async def disconnect(self):
        self.disconnects += 1
        await self._sender._disconnect()

    async def _call(self, sender, request, *a, **k):
        if not self.connected:
            raise ConnectionError("Cannot send requests while disconnected")
        if self.dead or self.hang_once > 0:
            self.hang_once = max(0, self.hang_once - 1)
            fut = asyncio.get_running_loop().create_future()
            self._sender.pending.append(fut)
            return await fut
        return "ok"

    def __call__(self, request):
        return self._call(self._sender, request)


@pytest.fixture(autouse=True)
def _shared_on(monkeypatch):
    ss.force(True)
    monkeypatch.setattr(ss, "idle_close_s", lambda: 0.05)
    monkeypatch.setattr(ss, "read_gap_s", lambda: 0.0)
    monkeypatch.setattr(ss, "write_gap_s", lambda: 0.0)
    monkeypatch.setattr(ss, "stall_s", lambda: 0.05, raising=False)
    yield
    ss.force(None)
    ss.set_mode(None)
    ss._entries.clear()


def _handle(made: list, key="s:stall"):
    async def _connect():
        c = LinkClient()
        made.append(c)
        return c
    return ss.SharedClient(key, 7, _connect, lambda: LinkClient())


@pytest.mark.asyncio
async def test_dead_shared_connection_is_not_handed_to_the_next_operation():
    """Таймаут на мёртвом подключении → следующая операция получает НОВОЕ."""
    made: list = []
    a = _handle(made)
    await a.connect()
    made[0].dead = True
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(a(GetHistoryRequest()), timeout=0.1)
    await a.disconnect()
    await asyncio.sleep(0.02)

    b = _handle(made)
    await b.connect()
    assert len(made) == 2, (
        "операция получила то же мёртвое подключение, на котором предыдущая "
        "упала TimeoutError — так один сбой прокси размножался по всем операциям")
    assert await b(GetHistoryRequest()) == "ok"
    assert made[0].disconnects >= 1, "зависшее подключение обязано быть закрыто"
    await b.disconnect()


@pytest.mark.asyncio
async def test_other_holders_get_a_link_error_not_an_endless_wait():
    """Второе дело, висящее на том же сокете, получает ConnectionError сразу,
    а не ждёт свой таймаут и не получает отмену (её читают как «стоп»)."""
    made: list = []
    a, b = _handle(made), _handle(made)
    await a.connect()
    await b.connect()
    assert len(made) == 1
    made[0].dead = True
    b_task = asyncio.ensure_future(b(GetHistoryRequest()))
    await asyncio.sleep(0)
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(a(GetHistoryRequest()), timeout=0.1)
    with pytest.raises(ConnectionError):
        await asyncio.wait_for(b_task, timeout=1.0)

    # Тот же держатель, переподключаясь, получает живое подключение.
    await b.connect()
    assert len(made) == 2
    assert await b(GetHistoryRequest()) == "ok"
    await a.disconnect()
    await b.disconnect()


@pytest.mark.asyncio
async def test_slow_request_on_a_live_connection_does_not_drop_it():
    """Медленный запрос — не мёртвый сокет: если за то же время подключение
    отвечало другим запросам, его не трогаем (лишний переконнект — тоже
    заметное для Telegram поведение)."""
    made: list = []
    a, b = _handle(made), _handle(made)
    await a.connect()
    await b.connect()
    made[0].hang_once = 1
    a_task = asyncio.ensure_future(asyncio.wait_for(a(GetHistoryRequest()), timeout=0.1))
    await asyncio.sleep(0.01)
    assert await b(GetHistoryRequest()) == "ok"
    with pytest.raises(asyncio.TimeoutError):
        await a_task
    await a.disconnect()
    c = _handle(made)
    await c.connect()
    assert len(made) == 1, "живое подключение закрыто из-за одного медленного запроса"
    assert made[0].connected
    await b.disconnect()
    await c.disconnect()


# ── подключение: повтор после сетевого сбоя ─────────────────────────────────

class _ProxyClient:
    def __init__(self):
        self._infragram_transport = "bound"
        # Кортеж PySocks, как его отдаёт _parse_proxy: тип, хост, порт, rdns,
        # логин, пароль.
        self._proxy = (2, "10.0.0.9", 1080, True, "login", "s3cret")
        self.disconnected = False

    async def disconnect(self):
        self.disconnected = True


@pytest.fixture
def exclusive(monkeypatch):
    """Путь самого подключения (его же зовёт общий хаб под _no_share)."""
    ss.force(False)
    sleeps: list = []
    _orig = asyncio.sleep

    async def _fast(d):
        sleeps.append(d)
        await _orig(0)

    monkeypatch.setattr(am.asyncio, "sleep", _fast)
    monkeypatch.setenv("TG_CONNECT_RETRY_BACKOFF", "2,6")
    yield sleeps


def _patch_connect(monkeypatch, fails: int):
    made: list = []

    def fake_make(*a, **k):
        c = _ProxyClient()
        made.append(c)
        return c

    async def fake_connect(client, acc, action_type):
        if len(made) <= fails:
            raise asyncio.TimeoutError()

    monkeypatch.setattr(am, "_make_client", fake_make)
    monkeypatch.setattr(am, "_connect_and_track", fake_connect)
    return made


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def test_timeout_on_bound_proxy_is_retried_with_backoff(monkeypatch, exclusive, caplog):
    made = _patch_connect(monkeypatch, fails=1)
    caplog.set_level(logging.INFO, logger=am.log.name)
    client = _run(am.connect_client("sess-a", {"id": 41}, "invite"))
    assert client is made[-1]
    assert len(made) == 2, "одно медленное рукопожатие с прокси не должно ронять операцию"
    assert len(exclusive) == 1 and exclusive[0] >= 2.0, "повтор — с паузой, а не сразу"
    assert made[0].disconnected, "неудачный клиент закрыт до повтора"
    text = caplog.text
    assert "acc=41" in text and "действие=invite" in text
    assert "транспорт=bound" in text and "прокси=10.0.0.9:1080" in text
    assert "TimeoutError" in text and "повтор 2/3" in text
    assert "s3cret" not in text and "login" not in text, "секреты прокси в лог не идут"
    assert "восстановлена" in text


def test_persistent_failure_is_not_hidden(monkeypatch, exclusive):
    """Постоянная ошибка не прячется за повторами: после них — та же ошибка."""
    made = _patch_connect(monkeypatch, fails=99)
    with pytest.raises(asyncio.TimeoutError):
        _run(am.connect_client("sess-b", {"id": 42}, "post"))
    assert len(made) == 3, "попыток = повторы + 1"
    assert len(exclusive) == 2
    assert all(c.disconnected for c in made)


def test_passive_probe_still_fails_fast(monkeypatch, exclusive):
    """Проверки готовности (retry_auth_dup=False) ждёт HTTP-запрос: им повторы
    не положены."""
    made = _patch_connect(monkeypatch, fails=99)
    with pytest.raises(asyncio.TimeoutError):
        _run(am.connect_client("sess-c", {"id": 43}, "probe", retry_auth_dup=False))
    assert len(made) == 1 and exclusive == []


def test_retries_can_be_switched_off(monkeypatch, exclusive):
    monkeypatch.setenv("TG_CONNECT_RETRY_BACKOFF", "")
    made = _patch_connect(monkeypatch, fails=99)
    with pytest.raises(asyncio.TimeoutError):
        _run(am.connect_client("sess-d", {"id": 44}, "post"))
    assert len(made) == 1


def test_proxy_isolation_is_never_retried(monkeypatch, exclusive):
    made: list = []

    def fake_make(*a, **k):
        c = _ProxyClient()
        made.append(c)
        return c

    async def boom(client, acc, action_type):
        raise am.ProxyIsolationError("strict")

    monkeypatch.setattr(am, "_make_client", fake_make)
    monkeypatch.setattr(am, "_connect_and_track", boom)
    with pytest.raises(am.ProxyIsolationError):
        _run(am.connect_client("sess-e", {"id": 45}, "post"))
    assert len(made) == 1 and exclusive == []


def test_link_label_has_no_proxy_credentials():
    label = am.link_label(_ProxyClient(), {"id": 5}, "analytics")
    assert label == "acc=5 действие=analytics транспорт=bound прокси=10.0.0.9:1080"
    assert am._proxy_endpoint({"proxy_type": "socks5", "addr": "h", "port": 9,
                               "username": "u", "password": "p"}) == "h:9"
