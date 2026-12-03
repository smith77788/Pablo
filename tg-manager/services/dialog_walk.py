"""Обход диалогов аккаунта, который не может ни зависнуть, ни закрутиться.

ЧТО ЛОМАЛОСЬ. Семь мест обходили `client.iter_dialogs()` вручную:

    while True:
        try:
            dialog = await _iter.__anext__()
        except StopAsyncIteration:
            break
        except Exception:
            continue          # «пропустить битый диалог»

Расчёт был на то, что ошибка относится к ОДНОМУ диалогу и следующий шаг
пойдёт дальше. Это не так: ошибка из `__anext__` — это ошибка загрузки
ЦЕЛОЙ пачки (`GetDialogsRequest`), а итератор Telethon при следующем вызове
повторяет ровно тот же запрос. Постоянная ошибка повторяется бесконечно:

* сессия отключилась → `ConnectionError('Cannot send requests while
  disconnected')` бросается СИНХРОННО, без единого `await`, который отдал бы
  управление. `continue` гоняет цикл, не уступая циклу событий, и вместе с
  ним встаёт ВЕСЬ процесс: бот, мини-апп, исполнитель операций. Сторож
  зависаний этого не видит — он сам живёт в том же цикле событий, а
  `asyncio.wait_for` вокруг прохода не срабатывает по той же причине;
* флуд-ожидание, которое Telethon помнит, тоже бросается без обращения к
  серверу — тот же намертво занятый процессор;
* мёртвая сессия (`AuthKeyUnregistered`) — каждый виток снова идёт в
  Telegram: бесконечная долбёжка запросами с аккаунта, который и так под
  подозрением.

Плюс шаг без потолка: зависший ответ сервера держал проход часами (так
залипал drift_detector, исправлено точечно в одном месте из семи).

ЧТО ТЕПЕРЬ. Один обход для всех: потолок на каждый шаг, а ЛЮБАЯ ошибка
загрузки пачки обход прекращает — повторять тот же запрос бессмысленно.
Обход помнит, что оборвался (`aborted`) и почему (`error`): тот, кому
неполный список опасен (скан своих каналов, по которому чистится база),
обязан это прочитать; тот, кто показывает список владельцу, может поднять
`error`, если не получил ни одного диалога, — и сбой уйдёт в уже готовую
обработку «мёртвая сессия / нет сети», а не превратится в «каналов нет».
"""

from __future__ import annotations

import asyncio
import logging

log = logging.getLogger(__name__)

# Потолок на один шаг обхода (одна пачка до 100 диалогов). Тот же, что у
# остальных операций account_manager (_OP_TIMEOUT).
DEFAULT_STEP_TIMEOUT = 45.0


class DialogWalk:
    """`async for dialog in DialogWalk(client, where="...", limit=500)`.

    Аргументы ключевыми словами, кроме `where` и `step_timeout`, уходят в
    `client.iter_dialogs` как есть.
    """

    def __init__(self, client, *, where: str,
                 step_timeout: float = DEFAULT_STEP_TIMEOUT, **iter_kwargs):
        self._client = client
        self._kwargs = iter_kwargs
        self._it = None
        self._where = where
        self._step_timeout = step_timeout
        self._done = False
        self.aborted = False          # обход оборвался, список НЕПОЛНЫЙ
        self.error: BaseException | None = None
        self.seen = 0                 # сколько диалогов отдано

    def __aiter__(self) -> "DialogWalk":
        return self

    async def __anext__(self):
        if self._done:
            raise StopAsyncIteration
        if self._it is None:
            self._it = self._client.iter_dialogs(**self._kwargs)
        try:
            dialog = await asyncio.wait_for(
                self._it.__anext__(), timeout=self._step_timeout)
        except StopAsyncIteration:
            self._done = True
            raise
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 — любой сбой пачки = конец обхода
            self._done = True
            self.aborted = True
            self.error = e
            if isinstance(e, asyncio.TimeoutError):
                log.warning("%s: шаг обхода диалогов завис дольше %.0fс — "
                            "обход прерван (получено %d)",
                            self._where, self._step_timeout, self.seen)
            else:
                log.warning("%s: обход диалогов оборван ошибкой %s — "
                            "получено %d", self._where, type(e).__name__,
                            self.seen)
            raise StopAsyncIteration from None
        self.seen += 1
        return dialog

    def raise_if_nothing(self) -> None:
        """Обход упал, не отдав ни одного диалога, — поднять исходную ошибку.

        Для экранов: пустой список при упавшем обходе значит «не знаем», а не
        «каналов нет», и исходная ошибка несёт, почему (мёртвая сессия, сеть).
        """
        if self.aborted and self.seen == 0 and self.error is not None:
            raise self.error
