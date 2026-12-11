"""Bind a chat's broadcast buttons to the displayed draft, not latest FSM data."""
from secrets import randbits


def new_preview_id() -> int:
    # At most 15 decimal digits so the Telegram callback fits its byte limit.
    return randbits(48) + 1


def matches_preview(data: dict, bot_id: int, preview_id: int) -> bool:
    expected = data.get("preview_id")
    expected_bot = data.get("bot_id")
    return (
        type(expected_bot) is int and expected_bot > 0 and expected_bot == bot_id
        and type(expected) is int and expected > 0 and expected == preview_id
    )
