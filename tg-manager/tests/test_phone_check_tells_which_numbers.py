"""Проверка номеров отдаёт ИМЕНА НОМЕРОВ, а не только счётчик.

Смысл операции «проверка номеров» — узнать, какие из загруженных номеров есть
в Telegram. Исполнитель (`op_worker._exec_phone_check`) считал три числа и
отдавал строку «📱 Проверено 200 номеров: ✅ 120 зарегистрированы, ❌ 80 нет»,
а сами результаты выбрасывал: ни одной строки в `operation_log`. КАКИЕ сто
двадцать — владелец не мог выяснить нигде. В боте список есть (там
`phone_checker_engine` зовут напрямую и отдают CSV), а всё, что идёт через
операцию, доезжало одним числом, то есть мини-апп терял сам ответ. Экран для
него был готов давно: `GET /api/miniapp/operations/{id}/log` умеет страницы,
фильтр по исходу, поиск по цели и выгрузку — туда просто никто не писал.

Второй дефект того же места — прогресс. `total_items` операции равен числу
НОМЕРОВ (`phone_check_submit`: `total_items=len(phones)`), а счётчик
прибавлялся на единицу за партию из двадцати пяти: двести номеров доходили до
«8 из 200», и ЗАВЕРШЁННАЯ операция показывала 4 %.

Отдельно закреплено, что «номера нет в Telegram» пишется как `skipped`, а не
`error`: это ОТВЕТ проверки, а не её сбой, и фильтр журнала по исходу не должен
считать такие строки неудачами (на них же стоит счётчик ошибок в списке
операций).
"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from tests.worker_source import worker_source


class RecordingPool:
    """Пул, который запоминает записи: и построчные, и пачкой."""

    def __init__(self) -> None:
        self.executes: list[tuple] = []
        self.manys: list[tuple] = []

    async def execute(self, query, *args):
        self.executes.append((query, args))
        return "UPDATE 1"

    async def executemany(self, query, rows):
        self.manys.append((query, list(rows)))
        return "INSERT"

    async def fetchval(self, query, *args):
        return None

    async def fetchrow(self, query, *args):
        return None

    async def fetch(self, query, *args):
        return []


def _run_check(phones, results):
    """Прогнать исполнителя на подставных результатах проверки."""
    from services import op_worker

    pool = RecordingPool()
    acc = {"id": 7, "session_str": "s", "phone": "+70000000000"}

    async def _batch(session, account, batch):
        return [results[p] for p in batch]

    with patch("services.resource_selector.select_account_rotated",
               AsyncMock(return_value=acc)), \
         patch.object(op_worker, "_claim_available_accounts",
                      AsyncMock(return_value=[acc])), \
         patch.object(op_worker, "_is_cancelled", AsyncMock(return_value=False)), \
         patch("services.phone_checker_engine.check_phones_batch", _batch), \
         patch.object(op_worker.asyncio, "sleep", AsyncMock(return_value=None)):
        out = asyncio.run(op_worker._exec_phone_check(
            pool, None, 4242, 555, {"phones": phones}))
    return out, pool


def test_a_repeat_does_not_check_the_same_numbers_again():
    """ImportContacts — одна из самых баноопасных серий запросов в Telegram.

    Повтор операции (авто после FloodWait или ручной) запускал исполнителя со
    всем списком заново: вторая такая серия тем же аккаунтом по номерам, ответ
    по которым уже есть.
    """
    from services import op_worker

    phones = ["+79990000001", "+79990000002", "+79990000003"]
    results = {p: {"phone": p, "registered": True} for p in phones}
    pool = RecordingPool()
    acc = {"id": 7, "session_str": "s"}
    seen: list = []

    async def _batch(session, account, batch):
        seen.extend(batch)
        return [results[p] for p in batch]

    with patch("services.resource_selector.select_account_rotated",
               AsyncMock(return_value=acc)), \
         patch.object(op_worker, "_claim_available_accounts",
                      AsyncMock(return_value=[acc])), \
         patch.object(op_worker, "_is_cancelled", AsyncMock(return_value=False)), \
         patch.object(op_worker, "settled_targets",
                      AsyncMock(return_value={phones[0]: "ok",
                                              phones[1]: "skip"})), \
         patch("services.phone_checker_engine.check_phones_batch", _batch), \
         patch.object(op_worker.asyncio, "sleep", AsyncMock(return_value=None)):
        out = asyncio.run(op_worker._exec_phone_check(
            pool, None, 4244, 555, {"phones": phones}))

    assert seen == [phones[2]], f"повторно проверены: {seen}"
    assert out["already"] == 2
    assert "2" in out["summary"] and "раньше" in out["summary"]
    # прогресс не начинается с нуля: два номера уже закрыты
    bumps = [a for q, a in pool.executes if "done_items=LEAST($2" in q]
    assert (2,) == bumps[0][1:], bumps


def test_nothing_left_to_check_is_not_a_failure():
    from services import op_worker

    phones = ["+79990000001"]
    with patch("services.resource_selector.select_account_rotated",
               AsyncMock(return_value={"id": 7, "session_str": "s"})), \
         patch.object(op_worker, "_claim_available_accounts",
                      AsyncMock(return_value=[{"id": 7, "session_str": "s"}])), \
         patch.object(op_worker, "settled_targets",
                      AsyncMock(return_value={phones[0]: "ok"})):
        out = asyncio.run(op_worker._exec_phone_check(
            RecordingPool(), None, 4245, 555, {"phones": phones}))
    assert out["status"] == "done"
    assert "уже проверены" in out["summary"]


def test_the_journal_key_is_one_door():
    """Запись и чтение нормализуют номер ОДНОЙ функцией.

    Разойдись они — возобновление считало бы закрытые номера неизвестными и
    проверяло бы их второй раз, то есть защита выглядела бы работающей.
    """
    from services.op_worker import _phone_target

    assert _phone_target("79990000001") == "+79990000001"
    assert _phone_target("+79990000001") == "+79990000001"
    assert _phone_target(" +7 999 ") == "+7 999"
    assert _phone_target(None) == ""
    src = worker_source()  # ядро и драйверы (R7)
    body = src[src.index("async def _exec_phone_check"):]
    body = body[:body.index("\nasync def ", 10)]
    assert "_phone_target(" in body
    assert 'isdigit()' not in body, (
        "нормализация номера снова списана внутрь исполнителя")


def _journal_rows(pool):
    rows = []
    for query, batch in pool.manys:
        assert "operation_log" in query, query
        rows.extend(batch)
    return rows


def test_every_number_gets_a_row_in_the_journal():
    phones = [f"+7999000{i:04d}" for i in range(30)]  # две партии: 25 + 5
    results = {p: {"phone": p, "registered": i % 2 == 0,
                   "username": f"u{i}" if i % 2 == 0 else None}
               for i, p in enumerate(phones)}
    out, pool = _run_check(phones, results)

    assert out["status"] == "done"
    rows = _journal_rows(pool)
    assert len(rows) == len(phones), (
        f"в журнал попало {len(rows)} строк на {len(phones)} номеров — "
        "результаты проверки снова выбрасываются")
    # Каждый номер назван, и назван читаемо.
    targets = {r[2] for r in rows}
    assert targets == set(phones), targets ^ set(phones)
    # Операция — наша, шаги пронумерованы подряд.
    assert {r[0] for r in rows} == {4242}
    assert sorted(r[1] for r in rows) == list(range(1, len(phones) + 1))


def test_not_in_telegram_is_an_answer_not_a_failure():
    phones = ["+79990000001", "+79990000002", "+79990000003"]
    results = {
        phones[0]: {"phone": phones[0], "registered": True, "username": "ivan",
                    "first_name": "Иван", "premium": True},
        phones[1]: {"phone": phones[1], "registered": False},
        phones[2]: {"phone": phones[2], "registered": None,
                    "error": "FLOOD_WAIT"},
    }
    out, pool = _run_check(phones, results)
    rows = {r[2]: r for r in _journal_rows(pool)}

    assert rows[phones[0]][3] == "ok"
    assert rows[phones[1]][3] == "skip", (
        "«номера нет в Telegram» снова помечено ошибкой — и фильтр журнала "
        "посчитает такую строку неудачей, и возобновление проверит номер "
        "второй раз (settled_targets читает 'ok' и 'skip')")
    assert rows[phones[2]][3] == "error"
    # Подпись найденного номера называет, КТО это.
    assert "@ivan" in rows[phones[0]][4] and "Иван" in rows[phones[0]][4]
    # Владельцу — по-русски, без кода Telegram в тексте.
    assert "FLOOD_WAIT" not in rows[phones[2]][4]
    assert out["registered"] == 1 and out["not_registered"] == 1 and out["errors"] == 1
    # Подпись итога ведёт к списку, а не оставляет владельца с числом.
    assert "лог" in out["summary"].lower()


def test_a_failed_batch_still_names_its_numbers():
    phones = [f"+7999100{i:04d}" for i in range(5)]

    async def _boom(session, account, batch):
        raise RuntimeError("session dead")

    from services import op_worker
    pool = RecordingPool()
    acc = {"id": 7, "session_str": "s"}
    with patch("services.resource_selector.select_account_rotated",
               AsyncMock(return_value=acc)), \
         patch.object(op_worker, "_claim_available_accounts",
                      AsyncMock(return_value=[acc])), \
         patch.object(op_worker, "_is_cancelled", AsyncMock(return_value=False)), \
         patch("services.phone_checker_engine.check_phones_batch", _boom), \
         patch.object(op_worker.asyncio, "sleep", AsyncMock(return_value=None)):
        asyncio.run(op_worker._exec_phone_check(
            pool, None, 4243, 555, {"phones": phones}))

    rows = _journal_rows(pool)
    assert len(rows) == len(phones), "номера сорвавшейся партии остались без следа"
    assert all(r[3] == "error" for r in rows)
    # Текст владельцу — русский, без текста исключения.
    assert all("session dead" not in r[4] for r in rows)
    assert all(any(ch.isalpha() and ch.lower() in "абвгдеёжзийклмнопрстуфхцчшщъыьэюя"
                   for ch in r[4]) for r in rows)


def test_progress_counts_numbers_not_batches():
    phones = [f"+7999200{i:04d}" for i in range(30)]
    results = {p: {"phone": p, "registered": True} for p in phones}
    _, pool = _run_check(phones, results)

    bumps = [(q, a) for q, a in pool.executes
             if "operation_queue" in q and "done_items" in q]
    assert bumps, "прогресс операции не двигается вовсе"
    added = 0
    for query, args in bumps:
        assert "done_items+1 " not in query and not query.endswith("done_items+1"), (
            "прогресс снова прибавляется по единице за партию: двести номеров "
            "дойдут до «8 из 200»")
        # Прибавляется размер партии, и не выше заявленного total_items.
        assert "LEAST" in query, query
        added += args[1]
    assert added == len(phones), f"насчитано {added} из {len(phones)}"


def test_empty_list_is_refused_in_russian():
    from services import op_worker
    out = asyncio.run(op_worker._exec_phone_check(
        RecordingPool(), None, 1, 1, {"phones": []}))
    assert out["status"] == "failed"
    assert "пуст" in out["summary"]


# ── Экран лога: «пропущено» не красное ───────────────────────────────────────
# Половина честного результата проверки номеров («В Telegram не найден»)
# красилась красным и попадала в чип «🔴 Пропущено»: операция, отработавшая
# ровно как задумано, выглядела наполовину сломанной.

import json
import re
import subprocess
from pathlib import Path

# Разметка и все экраны: функции журнала операции частью живут в модулях
# (renderOpLogChips — в screens/op_log_outcomes.js).
from tests.miniapp_source import miniapp_source  # noqa: E402

HTML = miniapp_source()


def _fn(name: str) -> str:
    m = re.search(r"\nfunction " + name + r"\s*\(", HTML)
    assert m, f"{name} не найдена"
    i = HTML.index("{", m.start())
    depth = 0
    for j in range(i, len(HTML)):
        if HTML[j] == "{":
            depth += 1
        elif HTML[j] == "}":
            depth -= 1
            if depth == 0:
                return HTML[m.start():j + 1]
    raise AssertionError(f"{name}: не нашёл конец тела")


def test_skipped_is_neutral_not_red():
    js = _fn("_opLogBadge") + "\nconsole.log(JSON.stringify({" + ",".join(
        f"{json.dumps(k)}:_opLogBadge({json.dumps(k)})"
        for k in ("ok", "started", "skipped", "skip", "error", "failed", "")
    ) + "}));"
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True,
                         timeout=30)
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout)
    assert got["ok"] == "b-gr"
    assert got["started"] == "b-bl"
    assert got["skipped"] == "b-gy", (
        "«пропущено» снова красится как ошибка: честный результат проверки "
        "номеров выглядит сбоем")
    assert got["skip"] == "b-gy"
    assert got["error"] == "b-rd" and got["failed"] == "b-rd"
    assert got[""] == "b-rd"


def test_skipped_chip_is_not_red_either():
    body = _fn("renderOpLogChips")
    assert "'⚪ '" in body or '"⚪ "' in body, (
        "чип среза «Пропущено» снова помечен красным кружком")
    assert "skipped" in body
