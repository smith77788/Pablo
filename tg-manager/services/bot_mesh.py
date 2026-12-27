import json
from datetime import datetime, timedelta, timezone
import uuid

DROP_EXPIRED = "drop_expired"
DROP_MAX_DEPTH = "drop_max_depth"
DROP_DUPLICATE = "drop_duplicate"
DROP_CYCLE = "drop_cycle"
DROP_NO_ROUTE = "drop_no_route"


def make_envelope(owner_id: int, origin_bot: int, route: list, deadline_sec: int = 300, payload: dict = None) -> dict:
    now = datetime.now(timezone.utc)
    deadline_at = now + timedelta(seconds=deadline_sec)
    return {
        "task_id": str(uuid.uuid4()),
        "owner_id": owner_id,
        "origin_bot": origin_bot,
        "route": route,
        "step": 0,
        "depth": 0,
        "trace": [origin_bot],
        "status": "running",
        "deadline_at": deadline_at,
        "payload": payload or {}
    }


def target_of(env: dict):
    route = env.get("route", [])
    step = env.get("step", 0)
    if step < len(route):
        return route[step]
    return None


def should_process(env: dict, max_depth: int = 10, max_visits: int = 3, seen_steps=None) -> tuple[bool, str | None]:
    deadline = env.get("deadline_at")
    if deadline:
        if isinstance(deadline, str):
            try:
                deadline = datetime.fromisoformat(deadline)
            except Exception:
                deadline = None
        if deadline and datetime.now(timezone.utc) > deadline:
            return False, DROP_EXPIRED

    if env.get("depth", 0) > max_depth:
        return False, DROP_MAX_DEPTH

    trace = env.get("trace", [])
    if max_visits and trace:
        current_target = target_of(env)
        if current_target:
            bot_id = current_target.get("bot")
            if bot_id and trace.count(bot_id) >= max_visits:
                return False, DROP_CYCLE

    if seen_steps is not None:
        step = env.get("step", 0)
        target = target_of(env)
        bot_id = target.get("bot") if target else None
        if (env.get("task_id"), step, bot_id) in seen_steps:
            return False, DROP_DUPLICATE

    if not target_of(env):
        return False, DROP_NO_ROUTE

    return True, None


def advance(env: dict) -> dict:
    new_env = dict(env)
    target = target_of(env)
    new_env["step"] = new_env.get("step", 0) + 1
    new_env["depth"] = new_env.get("depth", 0) + 1
    if target:
        new_env.setdefault("trace", []).append(target.get("bot"))
    route = new_env.get("route", [])
    if new_env["step"] >= len(route):
        new_env["status"] = "done"
    return new_env


def is_terminal(env: dict) -> bool:
    return env.get("status") in ("done", "failed") or target_of(env) is None


def encode_message(env: dict) -> str:
    return f"/mesh {json.dumps(env, default=str)}"


def decode_message(text: str) -> dict | None:
    if not text or not text.startswith("/mesh "):
        return None
    payload_str = text[6:].strip()
    try:
        return json.loads(payload_str)
    except Exception:
        return None


def process_incoming(env: dict) -> dict:
    ok, reason = should_process(env)
    if not ok:
        return {"action": "drop", "reason": reason}
    
    target = target_of(env)
    if not target:
        return {"action": "drop", "reason": DROP_NO_ROUTE}
    
    next_env = advance(env)
    if target_of(next_env) is None and next_env.get("status") == "done":
        return {"action": "forward", "to_bot": target.get("bot"), "capability": target.get("capability"), "next_env": next_env}
    
    if is_terminal(next_env):
        return {"action": "terminal", "next_env": next_env}
    
    return {
        "action": "forward",
        "to_bot": target.get("bot"),
        "capability": target.get("capability"),
        "next_env": next_env
    }
