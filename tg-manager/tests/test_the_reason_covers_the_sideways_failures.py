"""Причина отказа покрывает и то, что случается рядом с базой.

`services/owner_reason` переводил понятные сбои базы: занято, длинно, большое
число, связанная запись удалена, база молчит. Всё остальное оставалось общим
«Внутренняя ошибка сервера. Повторите позже.» — и с ним в эту воронку попали
четыре случая, где общая фраза ВРЁТ владельцу про то, что делать:

* нет доступа (PermissionError) — повторять запрещённое бессмысленно, и это
  вообще не поломка;
* кончилось место на диске — повтор гарантированно не выйдет, пока не
  освободят;
* внешний сервис не ответил (aiohttp) — поломка не наша, и «внутренняя
  ошибка сервера» отправляет искать беду не там;
* две записи столкнулись за одну строку (deadlock, ошибка сериализации) —
  единственный случай, где «повторите» действительно правда.

25.12.2026 все двери мини-аппа переведены на этот разборщик, поэтому каждая
новая ветка здесь слышна сразу во всём приложении — и каждая обязана быть
правдой, а не догадкой.
"""
from __future__ import annotations

import asyncio
import errno

import asyncpg
import pytest

from services import owner_reason


def test_no_access_is_not_a_breakdown():
    r = owner_reason.classify(PermissionError("чужая запись"))
    assert r.status == 403 and r.code == "forbidden"
    assert "повтор" not in r.message.lower(), (
        "запрещённое предлагается повторить")


def test_a_full_disk_does_not_ask_for_a_retry():
    r = owner_reason.classify(OSError(errno.ENOSPC, "No space left on device"))
    assert r.status == 507 and r.code == "no_space"
    assert "место" in r.message


def test_another_errno_is_not_mistaken_for_a_full_disk():
    """OSError — это и обрыв связи: подменять его «кончилось место» нельзя."""
    r = owner_reason.classify(OSError(errno.EPIPE, "Broken pipe"))
    assert r.code != "no_space"


def test_an_outside_service_is_not_our_breakdown():
    aiohttp = pytest.importorskip("aiohttp")
    exc = aiohttp.ClientError("пример")
    r = owner_reason.classify(exc)
    assert r.status == 503 and r.code == "upstream"


def test_a_deadlock_is_the_one_case_where_retry_is_true():
    r = owner_reason.classify(asyncpg.DeadlockDetectedError("deadlock"))
    assert r.status == 503 and r.code == "conflict_retry"
    assert "повторите" in r.message.lower()


def test_the_old_branches_did_not_move():
    """Частные случаи разбираются ДО общих: «кончилось место» — тоже OSError,
    а ConnectionError — его подкласс."""
    assert owner_reason.classify(ConnectionError("x")).code == "timeout"
    assert owner_reason.classify(asyncio.TimeoutError()).code == "timeout"
    assert owner_reason.classify(asyncpg.UniqueViolationError("x")).code == "duplicate"


def test_the_unknown_is_still_unknown():
    """Выдумывать причину нельзя: неизвестное остаётся общей фразой и 500."""
    r = owner_reason.classify(ValueError("что-то своё"))
    assert r.status == 500 and r.code == "error"
    assert r.message == owner_reason.GENERIC


def test_the_hint_phrase_only_covers_the_unknown():
    """Подсказка ручки не затирает НАЙДЕННУЮ причину: «Файл не загружен» вместо
    «на диске кончилось место» — потеря того, ради чего всё делалось."""
    import json

    resp = owner_reason.response(OSError(errno.ENOSPC, "x"), fallback="Файл не загружен.")
    body = json.loads(resp.body.decode("utf-8"))
    assert body["code"] == "no_space" and "место" in body["error"]
    resp = owner_reason.response(ValueError("x"), fallback="Файл не загружен.")
    body = json.loads(resp.body.decode("utf-8"))
    assert body["error"] == "Файл не загружен."
