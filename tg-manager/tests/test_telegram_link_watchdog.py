"""Сторож связи с Telegram: молчащее подключение чинится на ходу.

Жалоба владельца: операции падают «связь с Telegram оборвалась
(TimeoutError)», а аккаунты должны работать. Прокси иногда молча теряет
соединение; Telethon замечает это своим пингом только через 60–120 секунд,
и все запросы аккаунта до этого падают по таймауту вызывающего.

Сторож (services/tg_link_watchdog) должен: заметить тишину за секунды,
проверить подключение пингом, при мёртвом подключении запустить штатное
переподключение Telethon тем же транспортом и дождаться ответа на тот же
запрос — вызывающий получает результат, а не ошибку. Живое, но медленное
подключение он не трогает.
"""
from __future__ import annotations

import asyncio
import logging

import pytest

from services import tg_link_watchdog as lw

FAST = 0.05


class GetHistoryRequest:
    """Обычный читающий запрос."""


class FakePing:
    """Пинг сторожа (в проде — telethon PingRequest)."""


class RpcFail(Exception):
    """Ответ Telegram с ошибкой."""


class FakeSender:
    """Как MTProtoSender: send() кладёт запрос в pending и отдаёт future;
    `_start_reconnect` переподключает и отправляет pending заново."""

    def __init__(self, *, alive: bool, answer_after: float = 0.0,
                 heal_on_reconnect: bool = True, reply=lambda r: "ok"):
        self.alive = alive
        self.answer_after = answer_after
        self.heal_on_reconnect = heal_on_reconnect
        self.reply = reply
        self.pending: list[tuple[object, asyncio.Future]] = []
        self.sent: list[str] = []
        self.reconnects = 0
        self._reconnecting = False

    def send(self, request, ordered=False):
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        self.sent.append(type(request).__name__)
        self.pending.append((request, fut))
        if self.alive:
            delay = 0.0 if isinstance(request, FakePing) else self.answer_after
            loop.call_later(delay, self._answer, request, fut)
        return fut

    def _answer(self, request, fut):
        if fut.done():
            return
        try:
            fut.set_result(self.reply(request))
        except Exception as e:  # ответ Telegram с ошибкой
            fut.set_exception(e)

    def _start_reconnect(self, error):
        self.reconnects += 1
        self._reconnecting = True
        loop = asyncio.get_running_loop()

        def _done():
            self._reconnecting = False
            if not self.heal_on_reconnect:
                return
            self.alive = True
            for req, fut in list(self.pending):
                if not fut.done():
                    self.sent.append(type(req).__name__ + "(повтор)")
                    loop.call_soon(self._answer, req, fut)

        loop.call_later(FAST, _done)


class FakeClient:
    def __init__(self, sender: FakeSender):
        self._sender = sender
        self._infragram_transport = "bound"

    async def _call(self, sender, request, *a, **k):
        return await sender.send(request)

    def __call__(self, request):
        return self._call(self._sender, request)


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.setattr(lw, "probe_after_s", lambda: FAST)
    monkeypatch.setattr(lw, "pong_timeout_s", lambda: FAST)
    monkeypatch.setattr(lw, "_ping_request", lambda: FakePing())


def _client(sender, dead_calls=None):
    c = FakeClient(sender)
    lw.install(c, account_id=77,
               on_dead=(lambda: dead_calls.append(1)) if dead_calls is not None else None)
    return c


def test_dead_connection_is_healed_and_request_answered(caplog):
    """Молчащее подключение: пинг без ответа → переподключение → тот же
    запрос получает ответ. Вызывающий не видит ни таймаута, ни ошибки."""
    sender = FakeSender(alive=False)
    dead = []

    async def run():
        c = _client(sender, dead)
        return await asyncio.wait_for(c(GetHistoryRequest()), timeout=2.0)

    with caplog.at_level(logging.INFO):
        assert asyncio.run(run()) == "ok"
    assert sender.reconnects == 1, "мёртвое подключение не переподключено"
    assert "GetHistoryRequest(повтор)" in sender.sent
    assert dead == [1], "плохой прокси не отмечен"
    text = caplog.text
    assert "acc=77" in text and "переподключаемся тем же транспортом" in text
    assert "восстановлена на ходу" in text


def test_slow_but_alive_connection_is_not_reconnected():
    """Подключение отвечает на пинг — запрос просто медленный, ждём его."""
    sender = FakeSender(alive=True, answer_after=FAST * 8)

    async def run():
        c = _client(sender)
        return await asyncio.wait_for(c(GetHistoryRequest()), timeout=2.0)

    assert asyncio.run(run()) == "ok"
    assert sender.reconnects == 0
    assert "FakePing" in sender.sent, "медленный запрос не проверен пингом"


def test_fast_answer_sends_no_ping():
    sender = FakeSender(alive=True)

    async def run():
        c = _client(sender)
        return await c(GetHistoryRequest())

    assert asyncio.run(run()) == "ok"
    assert sender.sent == ["GetHistoryRequest"]


def test_telegram_error_passes_through_unchanged():
    def reply(req):
        if isinstance(req, FakePing):
            return "pong"
        raise RpcFail("USER_PRIVACY_RESTRICTED")

    sender = FakeSender(alive=True, reply=reply)

    async def run():
        c = _client(sender)
        return await c(GetHistoryRequest())

    with pytest.raises(RpcFail):
        asyncio.run(run())
    assert sender.reconnects == 0


def test_reconnects_are_capped_and_caller_timeout_decides():
    """Переподключение не помогло — не крутимся бесконечно: не больше
    MAX_RECONNECTS_PER_REQUEST, дальше решает таймаут вызывающего."""
    sender = FakeSender(alive=False, heal_on_reconnect=False)

    async def run():
        c = _client(sender)
        await asyncio.wait_for(c(GetHistoryRequest()), timeout=1.0)

    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(run())
    assert sender.reconnects == lw.MAX_RECONNECTS_PER_REQUEST


def test_caller_cancel_cancels_inner_request():
    sender = FakeSender(alive=False, heal_on_reconnect=False)
    holder = {}

    async def run():
        c = _client(sender)
        t = asyncio.ensure_future(c(GetHistoryRequest()))
        await asyncio.sleep(FAST / 2)
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
        await asyncio.sleep(0)
        holder["fut"] = sender.pending[0][1]

    asyncio.run(run())
    assert holder["fut"].cancelled(), "внутренний запрос остался висеть"


def test_watchdog_off_keeps_old_behaviour(monkeypatch):
    """TG_LINK_PROBE_SEC=0 — сторож выключен: ни пингов, ни переподключений."""
    monkeypatch.setattr(lw, "probe_after_s", lambda: 0.0)
    sender = FakeSender(alive=False)

    async def run():
        c = _client(sender)
        await asyncio.wait_for(c(GetHistoryRequest()), timeout=0.4)

    with pytest.raises(asyncio.TimeoutError):
        asyncio.run(run())
    assert sender.reconnects == 0 and sender.sent == ["GetHistoryRequest"]


def test_env_zero_disables(monkeypatch):
    monkeypatch.undo()
    monkeypatch.setenv("TG_LINK_PROBE_SEC", "0")
    assert lw.probe_after_s() == 0.0
    monkeypatch.setenv("TG_LINK_PROBE_SEC", "")
    assert lw.probe_after_s() == 4.0


def test_every_account_client_gets_the_watchdog_before_pacing():
    """Сторож ставится в _make_client каждому клиенту аккаунта, и раньше
    обёртки темпа: паузы темпа не должны считаться тишиной подключения."""
    import inspect

    from services import account_manager as am

    src = inspect.getsource(am._make_client)
    assert "tg_link_watchdog" in src and "_lw.install(_client" in src
    assert src.index("_lw.install(_client") < src.index("_wrap_client_flood_floor(_client")
