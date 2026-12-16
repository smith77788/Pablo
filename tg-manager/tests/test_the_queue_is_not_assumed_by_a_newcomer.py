"""Сбой запроса об аренде не делает новичка держателем очереди.

РАЗРЫВ. `replica_guard.acquire_executor_lease` при любом исключении возвращает
True — fail-open. Обоснование в докстринге говорит про лимиты: «без БД процесс
всё равно ничего не сделает, а пауза исполнителя из-за сетевого блипа
останавливает ВСЕ операции продукта — это дороже, чем маловероятный краткий
разъезд лимитов».

Для процесса, который аренду УЖЕ держит, это верно: блип не меняет того, кто
держатель, и останавливать живую работу из-за одного неудачного запроса
действительно дороже.

Для только что запустившегося процесса — нет, и цена совсем другая. Первое же
действие держателя аренды — `_reset_stale_running`, то есть
`UPDATE operation_queue SET status='pending', done_items=0 WHERE status='running'`.
Ровно от этого аренда и защищает (см. докстринг самого `replica_guard`:
«сторожа зависших операций возвращают в очередь всё, что висит в 'running', то
есть и живые операции соседа»). Значит, блип на ПЕРВОЙ попытке нового процесса
стоит не «разъезда лимитов», а перезапуска живых операций соседа: те же
приглашения тем же людям, второй пост в канал, обнулённый прогресс и
потраченная единица бюджета живучести. И случается это ровно тогда, когда
опаснее всего — на деплое, когда старый процесс ещё работает.

ЧЕМ ЛЕЧИТСЯ. Fail-open остаётся, но только для того, кто по своим последним
достоверным данным и есть держатель. Блип не меняет, кто держит аренду, —
значит, на сбое запроса процесс сохраняет последнюю известную правду о себе, а
не выдумывает её. Не знает про себя ничего — очередь не берёт и ждёт
следующего круга (10 с), что для этого случая и есть правильная цена.
"""
from __future__ import annotations

import asyncio

import pytest


class _Row(dict):
    pass


class _Pool:
    """Пул, который отдаёт заданный ответ на аренду либо падает."""

    def __init__(self, answers):
        self._answers = list(answers)
        self.calls = 0

    async def fetchrow(self, *_a, **_kw):
        self.calls += 1
        ans = self._answers.pop(0) if self._answers else None
        if isinstance(ans, Exception):
            raise ans
        return ans

    async def execute(self, *_a, **_kw):
        return "UPDATE 1"


@pytest.fixture
def rg():
    from services import replica_guard
    # Вера процесса в свою аренду — состояние модуля; тесты не должны
    # протекать друг в друга. Сохраняем прежнее значение И сбрасываем на
    # ЧИСТОЕ перед тестом: holds_executor_lease() проверяет только, что
    # _lease_held_by непустой и подтверждение свежее, БЕЗ сверки, что держатель
    # — этот процесс. Поэтому любой предыдущий тест шарда, оставивший аренду
    # занятой (в CI состав шарда плавает), делал бы «новичок не держит» ложно
    # красным. Сброс на входе чинит изоляцию независимо от порядка прогона.
    saved = getattr(replica_guard, "_lease_held_by", None)
    saved_at = getattr(replica_guard, "_lease_confirmed_at", 0.0)
    replica_guard._lease_held_by = None
    replica_guard._lease_confirmed_at = 0.0
    yield replica_guard
    if hasattr(replica_guard, "_lease_held_by"):
        replica_guard._lease_held_by = saved
    replica_guard._lease_confirmed_at = saved_at


def _counter(name: str) -> float:
    from services import metrics
    snap = metrics.snapshot().get("counters") or {}
    return float(sum(v for k, v in snap.items() if k.split("{")[0] == name))


def test_a_newcomer_does_not_assume_the_lease_when_the_query_fails(rg):
    """Новый процесс, не знающий про аренду ничего, на сбое очередь НЕ берёт."""
    pool = _Pool([RuntimeError("БД недоступна")])
    assert asyncio.run(rg.acquire_executor_lease(pool, "worker-новичок", "all")) is False, (
        "процесс, который аренду ни разу не получал, на сбое запроса объявил себя "
        "держателем — а значит сейчас сбросит живые операции соседа в очередь"
    )


def test_the_holder_keeps_working_when_the_query_fails(rg):
    """Самопроверка: держателя блип не останавливает — fail-open для него остаётся."""
    pool = _Pool([_Row(worker_id="worker-держатель"), RuntimeError("блип")])
    assert asyncio.run(rg.acquire_executor_lease(pool, "worker-держатель", "all")) is True
    assert asyncio.run(rg.acquire_executor_lease(pool, "worker-держатель", "all")) is True, (
        "держатель аренды остановился из-за одного неудачного запроса — это "
        "останавливает все операции продукта"
    )


def test_a_process_that_lost_the_lease_does_not_take_it_back_on_an_error(rg):
    """Проигравший аренду не возвращает её себе сбоем запроса."""
    pool = _Pool([_Row(worker_id="сосед"), RuntimeError("блип")])
    assert asyncio.run(rg.acquire_executor_lease(pool, "мы", "all")) is False
    assert asyncio.run(rg.acquire_executor_lease(pool, "мы", "all")) is False, (
        "процесс, которому аренду уже отказали, на сбое запроса решил, что она "
        "его — хотя очередь в этот момент разбирает другой"
    )


def test_the_planned_release_gives_up_the_belief_too(rg):
    """Отпустил аренду сам — больше не держатель, в том числе на сбое."""
    pool = _Pool([_Row(worker_id="мы"), RuntimeError("блип")])
    assert asyncio.run(rg.acquire_executor_lease(pool, "мы", "all")) is True
    asyncio.run(rg.release_executor_lease(pool, "мы"))
    assert asyncio.run(rg.acquire_executor_lease(pool, "мы", "all")) is False, (
        "процесс отпустил аренду при плановой остановке, но на сбое запроса "
        "снова считает её своей"
    )


@pytest.mark.parametrize("worker,answers", [
    ("новичок", [RuntimeError("БД недоступна")]),
    ("держатель", [_Row(worker_id="держатель"), RuntimeError("блип")]),
])
def test_the_failure_is_not_silent(rg, worker, answers):
    """Сбой запроса об аренде считается в обеих ветках — и в отказе, и в fail-open."""
    before = _counter("infragram_executor_lease_errors_total")
    pool = _Pool(answers)
    for _ in answers:
        asyncio.run(rg.acquire_executor_lease(pool, worker, "all"))
    assert _counter("infragram_executor_lease_errors_total") > before, (
        "сбой запроса об аренде исполнителя нигде не посчитан"
    )


def test_the_startup_cleanup_stays_behind_the_gate():
    """Самопроверка цепочки: уборка живых операций — только после взятия аренды.

    Если `_reset_stale_running` когда-нибудь окажется ПЕРЕД гейтом аренды, вся
    эта защита перестанет что-либо значить, а тесты выше будут по-прежнему
    зелёными: они проверяют только ответ `acquire_executor_lease`.
    """
    import ast
    import os

    src_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "services", "op_worker.py")
    with open(src_path, encoding="utf-8") as f:
        src = f.read()
    tree = ast.parse(src)
    run = next((n for n in ast.walk(tree)
                if isinstance(n, (ast.AsyncFunctionDef, ast.FunctionDef)) and n.name == "run"),
               None)
    assert run is not None, "в op_worker нет функции run"

    gate_line = None
    reset_line = None
    for node in ast.walk(run):
        if isinstance(node, ast.Call):
            name = getattr(node.func, "attr", getattr(node.func, "id", ""))
            if name == "acquire_executor_lease" and gate_line is None:
                gate_line = node.lineno
            if name == "_reset_stale_running" and reset_line is None:
                reset_line = node.lineno
    assert gate_line is not None, "в run нет гейта аренды исполнителя"
    assert reset_line is not None, "в run нет вызова _reset_stale_running"
    assert gate_line < reset_line, (
        "уборка зависших операций стоит ПЕРЕД гейтом аренды: процесс сбрасывает "
        "чужие живые операции в очередь, ещё не узнав, его ли это очередь"
    )


def test_the_holder_lets_go_once_the_lease_could_have_expired(rg, monkeypatch):
    """ЧТО БЫЛО: держатель на сбоях запроса считал себя держателем сколько
    угодно. База недоступна этому процессу дольше срока аренды (90 с) — срок
    в базе истекает, аренду законно берёт другой процесс, а этот продолжает
    разбирать очередь: два исполнителя на одни операции. Теперь fail-open
    держателя живёт, только пока срок в базе ещё не мог истечь."""
    now = [1000.0]
    monkeypatch.setattr(rg.time, "monotonic", lambda: now[0])
    pool = _Pool([_Row(worker_id="w-1"), RuntimeError("блип"),
                  RuntimeError("всё ещё"), _Row(worker_id="w-1")])
    assert asyncio.run(rg.acquire_executor_lease(pool, "w-1", "all")) is True
    now[0] += 20
    assert asyncio.run(rg.acquire_executor_lease(pool, "w-1", "all")) is True, \
        "короткий блип не должен останавливать держателя"
    now[0] += rg._EXEC_LEASE_TTL_S
    assert asyncio.run(rg.acquire_executor_lease(pool, "w-1", "all")) is False, \
        "срок аренды в базе уже мог истечь — работать дальше нельзя"
    # База ответила и аренда снова наша — работа продолжается.
    assert asyncio.run(rg.acquire_executor_lease(pool, "w-1", "all")) is True


def test_renewal_reply_delay_does_not_add_minutes_to_the_lease(rg, monkeypatch):
    from types import SimpleNamespace

    now = [1000.0]
    monkeypatch.setattr(rg, "time", SimpleNamespace(monotonic=lambda: now[0]))

    class SlowOnce:
        async def fetchrow(self, *_):
            if now[0] == 1000.0:
                now[0] += 25
                return _Row(worker_id="fixture-local")
            raise OSError("fixture interrupted socket")

    async def go():
        pool = SlowOnce()
        assert await rg.acquire_executor_lease(pool, "fixture-local")
        assert rg.holds_executor_lease()
        now[0] = 1000.0 + rg._EXEC_LEASE_TTL_S - rg._EXEC_LEASE_MARGIN_S
        assert not rg.holds_executor_lease()
        assert not await rg.acquire_executor_lease(pool, "fixture-local")

    asyncio.run(go())


def test_out_of_order_receipt_cannot_replace_newer_valid_confirmation(rg, monkeypatch):
    from types import SimpleNamespace

    now = [1000.0]
    monkeypatch.setattr(rg, "time", SimpleNamespace(monotonic=lambda: now[0]))

    async def go():
        requested, deliver = asyncio.Event(), asyncio.Event()

        class Old:
            async def fetchrow(self, *_):
                requested.set()
                await deliver.wait()
                return _Row(worker_id="fixture-local")

        pending = asyncio.create_task(rg.acquire_executor_lease(Old(), "fixture-local"))
        try:
            await requested.wait()
            now[0] = 1020.0
            assert await rg.acquire_executor_lease(_Pool([_Row(worker_id="fixture-local")]), "fixture-local")
            now[0] = 1080.0  # first receipt past usable window; new one still live
            deliver.set()
            assert await pending
            assert rg.holds_executor_lease()
            assert rg._lease_confirmed_at == 1020.0
        finally:
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)

    asyncio.run(go())


def test_hung_renewal_is_bounded_without_granting_a_newcomer(rg, monkeypatch):
    monkeypatch.setattr(rg, "_EXEC_LEASE_QUERY_TIMEOUT_S", 0.02, raising=False)

    class Unresponsive:
        async def fetchrow(self, *_):
            await asyncio.Event().wait()

    async def go():
        call = rg.acquire_executor_lease(Unresponsive(), "fixture-newcomer")
        assert await asyncio.wait_for(call, 0.4) is False
        assert not rg.holds_executor_lease()

    asyncio.run(go())
