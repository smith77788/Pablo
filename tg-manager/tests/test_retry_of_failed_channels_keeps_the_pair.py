"""Повтор упавших каналов массовой правки сохраняет пару «канал + аккаунт».

РАЗРЫВ. У `bulk_chan_exec` (массовая правка названия/описания/@/аватара,
удаление, очистка, выход) точечного повтора не было: журнал не знал об
отказах вовсе (это закрыто отдельно), а список целей здесь — не
идентификаторы, а ОБЪЕКТЫ: канал правит конкретный аккаунт, тот, в котором он
админ. Подставить в такой параметр список channel_id нельзя — исполнитель
отбивает его как «Некорректную привязку канала к аккаунту», то есть повтор
отчитался бы отказом по ВСЕЙ операции.

Поэтому у `retry_targets` появился режим `match_key`: повтор не собирает
список заново, а ОТБИРАЕТ из исходных пар те, по чьему каналу журнал назвал
ошибку. Порядок исходного списка сохраняется — он и есть порядок работы.

Канал, который правка прошла, в повтор не попадает: `collect_failed_targets`
исключает цели с успешной строкой, а исполнитель повтора ещё и читает журнал
предка (`retry_of_op` → `completed_targets`, только status='ok').
"""
from __future__ import annotations

import asyncio
import json

_LOOP: "asyncio.AbstractEventLoop | None" = None
OWNER = 991880


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


_PAIRS = [
    {"channel_id": -1001, "acc_id": 5, "title": "Новости"},
    {"channel_id": -1002, "acc_id": 7, "title": "Афиша"},
    {"channel_id": -1003, "acc_id": 9, "title": "Погода"},
]


def test_the_type_offers_a_targeted_retry():
    from services import operation_bus as obus

    assert obus.supports_retry_failed("bulk_chan_exec"), (
        "у массовой правки каналов нет точечного повтора, хотя журнал целей "
        "теперь называет упавшие каналы поимённо")


def test_the_subset_keeps_whole_pairs_and_their_order():
    from services import operation_bus as obus

    out = obus._retry_subset(_PAIRS, [-1003, -1001], "channel_id")
    assert out == [_PAIRS[0], _PAIRS[2]], (
        f"повтор потерял поля пары или переставил работу: {out}")
    assert obus._retry_subset(_PAIRS, [-1009], "channel_id") == [], (
        "в повтор попал канал, которого в операции не было")
    assert obus._retry_subset(None, [-1001], "channel_id") == [], (
        "список целей не разобран — повтор обязан быть пустым, а не упасть")


class _Pool:
    """Заглушка: исходная операция с одним упавшим каналом из трёх."""

    async def fetchrow(self, q, *a):
        if "FROM operation_queue" in q:
            return {"owner_id": OWNER, "op_type": "bulk_chan_exec",
                    "params": json.dumps({"op": "chan_about", "value": "текст",
                                          "channel_acc_pairs": _PAIRS}),
                    "status": "done", "stop_confirmed": True,
                    "review_required": False}
        return None

    async def fetch(self, q, *a):
        if "FROM operation_log" in q:
            return [{"target": "-1002", "status": "error"},
                    {"target": "-1001", "status": "ok"},
                    {"target": "-1003", "status": "ok"}]
        return []

    async def fetchval(self, q, *a):
        return None

    async def execute(self, q, *a):
        return "OK"


def test_the_retry_submits_the_failed_pair_only(monkeypatch):
    from services import operation_bus as obus

    seen: dict = {}

    async def _submit(pool, owner_id, op_type, params, **kw):
        seen.update({"op_type": op_type, "params": params, "kw": kw})
        return 4242

    async def _no_blocker(pool, op_id, row):
        return None

    monkeypatch.setattr(obus, "submit", _submit)
    monkeypatch.setattr(obus, "retry_blocker", _no_blocker)
    res = _run(obus.submit_retry_failed(_Pool(), OWNER, 11))
    assert res["ok"] and res["count"] == 1, f"повтор не поставлен: {res}"
    pairs = seen["params"]["channel_acc_pairs"]
    assert pairs == [_PAIRS[1]], (
        f"повтор ушёл не по упавшему каналу или потерял аккаунт: {pairs}")
    assert seen["params"].get("value") == "текст", (
        "повтор потерял параметры самой правки — он обязан повторять ту же "
        "операцию")


def test_the_executor_accepts_what_the_retry_submits(monkeypatch):
    """Доказательство режима: список одних channel_id исполнитель отбивает."""
    from services import op_worker

    res = _run(op_worker._exec_bulk_chan_exec(
        None, None, 1, OWNER,
        {"op": "chan_about", "value": "текст", "channel_acc_pairs": [-1002]}))
    assert res["status"] == "failed", (
        "исполнитель принял список без аккаунтов — тогда и режим match_key не "
        "нужен, проверьте измеритель")
