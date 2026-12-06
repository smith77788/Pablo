"""Регрессия: обход диалогов на постоянной ошибке крутился бесконечно.

Семь мест обходили `client.iter_dialogs()` вручную и на любой ошибке шага
делали `continue` — «пропустить битый диалог». Но ошибка шага — это ошибка
загрузки ЦЕЛОЙ пачки, и итератор Telethon на следующем шаге повторяет тот же
запрос. Отключённая сессия бросает `ConnectionError('Cannot send requests
while disconnected')` синхронно, без единого `await`, — цикл не уступал циклу
событий, и вставал ВЕСЬ процесс (бот, мини-апп, исполнитель операций), а
сторож зависаний, живущий в том же цикле событий, этого не видел.

Заглушка ниже повторяет поведение Telethon (`RequestIter.__anext__`): каждый
вызов снова бросает ту же ошибку, не отдавая управления. Чтобы старый код
давал красный тест, а не вечный прогон, после `_LIMIT` вызовов заглушка
бросает `_Spun` (BaseException — её не ловит `except Exception`).
"""
from __future__ import annotations

import asyncio
import pathlib
import re
from unittest.mock import patch

import pytest

from services import account_manager, entity_analyzer
from services.dialog_walk import DialogWalk

_LIMIT = 50


class _Spun(BaseException):
    """Обход повторил сбойный шаг десятки раз — это и есть вечный цикл."""


class _BrokenIter:
    def __init__(self, exc: BaseException):
        self.exc = exc
        self.calls = 0

    def __aiter__(self):
        return self

    async def __anext__(self):
        self.calls += 1
        if self.calls > _LIMIT:
            raise _Spun()
        raise self.exc            # синхронно, без уступки циклу событий


class _Client:
    def __init__(self, exc: BaseException):
        self.it = _BrokenIter(exc)

    def iter_dialogs(self, *a, **kw):
        return self.it

    async def connect(self):
        return None

    async def get_entity(self, *_a, **_kw):
        raise ValueError("нет в кэше")

    async def disconnect(self):
        return None


async def _noop(*_a, **_kw):
    return None


@pytest.mark.asyncio
async def test_walk_stops_on_first_batch_error():
    client = _Client(ConnectionError("Cannot send requests while disconnected"))
    walk = DialogWalk(client, where="test")
    got = [d async for d in walk]
    assert got == []
    assert client.it.calls == 1
    assert walk.aborted and isinstance(walk.error, ConnectionError)
    with pytest.raises(ConnectionError):
        walk.raise_if_nothing()


@pytest.mark.asyncio
async def test_walk_caps_a_hung_step():
    class _Hung:
        def iter_dialogs(self, **_kw):
            return self

        async def __anext__(self):
            await asyncio.sleep(3600)

    walk = DialogWalk(_Hung(), where="test", step_timeout=0.05)
    assert [d async for d in walk] == []
    assert walk.aborted


@pytest.mark.asyncio
async def test_get_dialogs_does_not_spin_on_disconnected_session():
    client = _Client(ConnectionError("Cannot send requests while disconnected"))
    with patch.object(account_manager, "_make_client", lambda *a, **k: client), \
         patch.object(account_manager, "_connect_and_track", _noop), \
         patch.object(account_manager, "safe_disconnect", _noop):
        with pytest.raises(account_manager.DialogsUnavailableError):
            await account_manager.get_dialogs("sess", raise_on_failure=True)
    assert client.it.calls == 1


@pytest.mark.asyncio
async def test_dialogs_stats_does_not_spin():
    client = _Client(ConnectionError("Cannot send requests while disconnected"))
    with patch.object(account_manager, "_make_client", lambda *a, **k: client), \
         patch.object(account_manager, "_connect_and_track", _noop), \
         patch.object(account_manager, "safe_disconnect", _noop):
        res = await account_manager.get_account_dialogs_stats("sess")
    assert client.it.calls == 1
    assert res.get("total", 0) == 0


@pytest.mark.asyncio
async def test_owned_scan_does_not_spin_and_is_marked_incomplete():
    """Скан своих каналов чистит базу по результату: оборванный обход обязан
    быть помечен неполным, иначе «канала нет» прочтётся как факт."""
    client = _Client(ConnectionError("Cannot send requests while disconnected"))
    with patch.object(account_manager, "_make_client", lambda *a, **k: client), \
         patch.object(account_manager, "safe_disconnect", _noop):
        res = await account_manager.scan_owned_assets("sess")
    assert client.it.calls == 1
    assert res["truncated"] is True


@pytest.mark.asyncio
async def test_channel_resolve_does_not_spin():
    client = _Client(ConnectionError("Cannot send requests while disconnected"))
    with pytest.raises(ValueError):
        await account_manager._resolve_channel_peer(client, -1001234567890)
    assert client.it.calls == 1


@pytest.mark.asyncio
async def test_oldest_message_scan_does_not_spin():
    client = _Client(ConnectionError("Cannot send requests while disconnected"))
    oldest, scanned = await entity_analyzer._scan_oldest_message_in_dialogs(
        client, user_id=1)
    assert (oldest, scanned) == (None, 0)
    assert client.it.calls == 1


def test_every_dialog_walk_goes_through_the_bounded_door():
    """Голый `iter_dialogs(` в сервисах и боте — только внутри DialogWalk."""
    root = pathlib.Path(__file__).resolve().parent.parent
    offenders = []
    for path in list(root.glob("services/**/*.py")) + list(root.glob("bot/**/*.py")):
        if path.name == "dialog_walk.py":
            continue
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            code = line.split("#", 1)[0]
            if re.search(r"\.iter_dialogs\(", code):
                offenders.append(f"{path.relative_to(root)}:{n}")
    assert not offenders, (
        "обход диалогов мимо services/dialog_walk.DialogWalk "
        "(без потолка на шаг и с риском вечного цикла): " + ", ".join(offenders))
