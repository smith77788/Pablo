"""Командная шина ядра: порядок стадий, единая квитанция, идемпотентность.

Конвейер любой мутирующей команды: AuthZ → Validation → Preflight →
Idempotency Key → Execution → ActionReceipt. Каждая проверка ниже ломается,
если стадии поменять местами или если отказ перестанет быть квитанцией.
"""
from __future__ import annotations

import uuid

import pytest

from core.commands import (
    CommandBus,
    CommandContext,
    CommandRejected,
    CommandSpec,
    MemoryReceiptStore,
    ReceiptStatus,
    Stage,
    parse_request_key,
)

CTX = CommandContext(owner_id=501, source="test")


def _spec(trace, *, atomic=False, execute=None, authorize=None, validate=None, preflight=None):
    async def _auth(ctx, payload):
        trace.append("authz")
        if authorize:
            authorize(ctx, payload)

    def _val(payload):
        trace.append("validation")
        if validate:
            return validate(payload)
        return payload

    async def _pre(ctx, data):
        trace.append("preflight")
        if preflight:
            preflight(ctx, data)

    async def _exe(ctx, data, conn):
        trace.append("execution")
        if execute:
            return await execute(ctx, data, conn)
        return {"n": data.get("n"), "op_id": 77}

    return CommandSpec("demo.act", _exe, authorize=_auth, validate=_val,
                       preflight=_pre, atomic=atomic)


async def test_stages_run_in_contract_order_and_return_one_receipt():
    trace = []
    bus = CommandBus()
    bus.register(_spec(trace))
    r = await bus.dispatch("demo.act", {"n": 3}, CTX)
    assert trace == ["authz", "validation", "preflight", "execution"]
    assert r.ok and r.status is ReceiptStatus.DONE and r.stage is Stage.DONE
    assert r.result == {"n": 3, "op_id": 77} and r.op_id == 77
    assert r.legacy_response() == {"ok": True, "n": 3, "op_id": 77}


@pytest.mark.parametrize("where,stage", [
    ("authorize", Stage.AUTHZ), ("validate", Stage.VALIDATION), ("preflight", Stage.PREFLIGHT),
])
async def test_a_rejection_stops_the_pipeline_and_names_its_stage(where, stage):
    trace = []

    def boom(*_a):
        raise CommandRejected("Нельзя")

    bus = CommandBus()
    bus.register(_spec(trace, **{where: boom}))
    r = await bus.dispatch("demo.act", {"n": 1}, CTX)
    assert "execution" not in trace
    assert r.status is ReceiptStatus.REJECTED and r.stage is stage and not r.ok
    assert r.legacy_response() == {"ok": False, "error": "Нельзя"}


async def test_english_validation_text_never_reaches_the_owner():
    def bad(_p):
        raise ValueError("invalid literal for int()")

    bus = CommandBus()
    bus.register(_spec([], validate=bad))
    r = await bus.dispatch("demo.act", {}, CTX)
    assert r.message == "Некорректные данные" and r.stage is Stage.VALIDATION


async def test_default_authz_refuses_a_command_without_owner():
    async def exe(ctx, data, conn):
        raise AssertionError("исполнитель не должен вызываться")

    bus = CommandBus()
    bus.register(CommandSpec("x", exe))
    r = await bus.dispatch("x", {}, CommandContext(owner_id=0))
    assert r.status is ReceiptStatus.REJECTED and r.stage is Stage.AUTHZ


async def test_unknown_command_is_a_receipt_not_a_crash():
    r = await CommandBus().dispatch("нет.такой", {}, CTX)
    assert r.status is ReceiptStatus.REJECTED


@pytest.mark.parametrize("atomic", [False, True])
async def test_same_request_key_executes_once_and_replays(atomic):
    trace = []
    bus = CommandBus(MemoryReceiptStore())
    bus.register(_spec(trace, atomic=atomic))
    key = str(uuid.uuid4())
    first = await bus.dispatch("demo.act", {"n": 5, "request_id": key}, CTX)
    second = await bus.dispatch("demo.act", {"n": 5, "request_id": key}, CTX)
    assert trace.count("execution") == 1
    assert first.status is ReceiptStatus.DONE
    assert second.status is ReceiptStatus.REPLAYED and second.ok
    assert second.result == first.result and second.op_id == 77
    assert second.legacy_response()["replayed"] is True


@pytest.mark.parametrize("atomic", [False, True])
async def test_same_key_with_other_content_is_a_conflict(atomic):
    trace = []
    bus = CommandBus(MemoryReceiptStore())
    bus.register(_spec(trace, atomic=atomic))
    key = str(uuid.uuid4())
    await bus.dispatch("demo.act", {"n": 5, "request_id": key}, CTX)
    r = await bus.dispatch("demo.act", {"n": 6, "request_id": key}, CTX)
    assert trace.count("execution") == 1
    assert r.status is ReceiptStatus.REJECTED and r.stage is Stage.IDEMPOTENCY


async def test_digest_is_taken_from_normalized_content():
    """«5» и 5 — одно намерение, если валидатор их приводит к одному."""
    trace = []
    bus = CommandBus(MemoryReceiptStore())
    bus.register(_spec(trace, validate=lambda p: {"n": int(p["n"])}))
    key = str(uuid.uuid4())
    await bus.dispatch("demo.act", {"n": "5", "request_id": key}, CTX)
    r = await bus.dispatch("demo.act", {"n": 5, "request_id": key}, CTX)
    assert r.replayed and trace.count("execution") == 1


async def test_failed_side_effect_is_not_repeated_under_the_same_key():
    calls = []

    async def exe(ctx, data, conn):
        calls.append(1)
        raise RuntimeError("telegram упал после отправки")

    bus = CommandBus(MemoryReceiptStore())
    bus.register(_spec([], execute=exe))
    key = str(uuid.uuid4())
    a = await bus.dispatch("demo.act", {"n": 1, "request_id": key}, CTX)
    b = await bus.dispatch("demo.act", {"n": 1, "request_id": key}, CTX)
    assert len(calls) == 1
    assert a.status is ReceiptStatus.FAILED and b.status is ReceiptStatus.FAILED
    assert not b.ok


async def test_rejection_from_executor_frees_the_key():
    calls = []

    async def exe(ctx, data, conn):
        calls.append(1)
        if len(calls) == 1:
            raise CommandRejected("Лимит тарифа")
        return {"ok_n": 1}

    bus = CommandBus(MemoryReceiptStore())
    bus.register(_spec([], execute=exe))
    key = str(uuid.uuid4())
    a = await bus.dispatch("demo.act", {"request_id": key}, CTX)
    b = await bus.dispatch("demo.act", {"request_id": key}, CTX)
    assert a.status is ReceiptStatus.REJECTED and a.stage is Stage.EXECUTION
    assert b.status is ReceiptStatus.DONE and len(calls) == 2


async def test_atomic_failure_leaves_no_receipt_so_retry_runs_clean():
    calls = []

    async def exe(ctx, data, conn):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("обрыв транзакции")
        return {"v": 1}

    bus = CommandBus(MemoryReceiptStore())
    bus.register(_spec([], execute=exe, atomic=True))
    key = str(uuid.uuid4())
    a = await bus.dispatch("demo.act", {"request_id": key}, CTX)
    b = await bus.dispatch("demo.act", {"request_id": key}, CTX)
    assert a.status is ReceiptStatus.FAILED and b.status is ReceiptStatus.DONE


async def test_receipts_are_scoped_by_owner():
    trace = []
    bus = CommandBus(MemoryReceiptStore())
    bus.register(_spec(trace))
    key = str(uuid.uuid4())
    await bus.dispatch("demo.act", {"n": 1, "request_id": key}, CTX)
    r = await bus.dispatch("demo.act", {"n": 1, "request_id": key}, CommandContext(owner_id=502))
    assert r.status is ReceiptStatus.DONE and trace.count("execution") == 2


@pytest.mark.parametrize("raw", [
    # Фиксированные значения: случайные id в параметрах ломают сбор тестов под pytest-xdist.
    "not-a-uuid", "fffb49e5-f99b-11f1-bbc2-37b6a57f5330",  # uuid1
    "D7870702-6B36-4965-BBD6-870419AF0665", 12345,  # uuid4 в верхнем регистре
])
async def test_request_key_must_be_canonical_uuid4(raw):
    with pytest.raises(ValueError):
        parse_request_key(raw, {})
    bus = CommandBus()
    bus.register(_spec([]))
    r = await bus.dispatch("demo.act", {"request_id": raw}, CTX)
    assert r.status is ReceiptStatus.REJECTED and r.stage is Stage.IDEMPOTENCY


def test_registering_two_specs_under_one_name_is_refused():
    async def exe(ctx, data, conn):
        return {}

    bus = CommandBus()
    bus.register(CommandSpec("dup", exe))
    with pytest.raises(ValueError):
        bus.register(CommandSpec("dup", exe))


def test_receipt_dict_shape_is_stable():
    from core.commands import ActionReceipt

    key = uuid.uuid4()
    r = ActionReceipt("a", 1, ReceiptStatus.DONE, Stage.DONE, request_id=key,
                      result={"x": 1}, op_id=5)
    assert r.to_dict() == {"ok": True, "action": "a", "status": "done", "stage": "done",
                           "replayed": False, "result": {"x": 1},
                           "request_id": str(key), "op_id": 5}
