from datetime import datetime, timedelta, timezone
import pytest

from services.bot_mesh import (
    make_envelope,
    target_of,
    should_process,
    advance,
    is_terminal,
    encode_message,
    decode_message,
    process_incoming,
    DROP_EXPIRED,
    DROP_MAX_DEPTH,
    DROP_DUPLICATE,
    DROP_CYCLE,
    DROP_NO_ROUTE,
)


def test_make_envelope_and_target():
    route = [
        {"bot": 101, "capability": "sales"},
        {"bot": 102, "capability": "support"},
    ]
    env = make_envelope(owner_id=555, origin_bot=100, route=route, deadline_sec=60)
    assert env["owner_id"] == 555
    assert env["origin_bot"] == 100
    assert env["step"] == 0
    assert env["depth"] == 0
    assert env["trace"] == [100]
    assert env["status"] == "running"
    
    tgt = target_of(env)
    assert tgt == {"bot": 101, "capability": "sales"}


def test_should_process_success():
    route = [{"bot": 101, "capability": "sales"}]
    env = make_envelope(owner_id=1, origin_bot=100, route=route)
    ok, reason = should_process(env)
    assert ok is True
    assert reason is None


def test_should_process_expired():
    past_time = datetime.now(timezone.utc) - timedelta(seconds=10)
    route = [{"bot": 101, "capability": "sales"}]
    env = make_envelope(owner_id=1, origin_bot=100, route=route, deadline_sec=1)
    env["deadline_at"] = past_time
    ok, reason = should_process(env)
    assert ok is False
    assert reason == DROP_EXPIRED


def test_should_process_max_depth():
    route = [{"bot": 101, "capability": "sales"}]
    env = make_envelope(owner_id=1, origin_bot=100, route=route)
    env["depth"] = 10
    ok, reason = should_process(env, max_depth=6)
    assert ok is False
    assert reason == DROP_MAX_DEPTH


def test_should_process_cycle():
    route = [{"bot": 101, "capability": "sales"}]
    env = make_envelope(owner_id=1, origin_bot=100, route=route)
    env["trace"] = [100, 101, 101, 101]
    ok, reason = should_process(env, max_visits=2)
    assert ok is False
    assert reason == DROP_CYCLE


def test_should_process_duplicate_step():
    route = [{"bot": 101, "capability": "sales"}]
    env = make_envelope(owner_id=1, origin_bot=100, route=route)
    seen = {(env["task_id"], 0, 101)}
    ok, reason = should_process(env, seen_steps=seen)
    assert ok is False
    assert reason == DROP_DUPLICATE


def test_advance_and_terminal():
    route = [
        {"bot": 101, "capability": "sales"},
    ]
    env = make_envelope(owner_id=1, origin_bot=100, route=route)
    nxt = advance(env)
    assert nxt["step"] == 1
    assert nxt["depth"] == 1
    assert 101 in nxt["trace"]
    assert nxt["status"] == "done"
    assert is_terminal(nxt) is True


def test_code_and_decode_message():
    route = [{"bot": 101, "capability": "sales"}]
    env = make_envelope(owner_id=42, origin_bot=100, route=route, payload={"lead": 99})
    wire = encode_message(env)
    assert wire.startswith("/mesh ")

    decoded = decode_message(wire)
    assert decoded is not None
    assert decoded["task_id"] == env["task_id"]
    assert decoded["owner_id"] == 42
    assert decoded["payload"] == {"lead": 99}

    assert decode_message("Hello world") is None
    assert decode_message("/mesh invalid json") is None


def test_process_incoming_flow():
    route = [
        {"bot": 101, "capability": "sales"},
        {"bot": 102, "capability": "crm"},
    ]
    env = make_envelope(owner_id=1, origin_bot=100, route=route)
    res = process_incoming(env)
    assert res["action"] == "forward"
    assert res["to_bot"] == 101
    assert res["capability"] == "sales"

    nxt = res["next_env"]
    res2 = process_incoming(nxt)
    assert res2["action"] == "terminal"
