"""Bounded, deterministic suggestions for an occupied address in an owned geo plan."""
from __future__ import annotations

import re
from collections.abc import Iterable

from services.username_engine import is_valid_username, transliterate

MAX_ALTERNATIVES = 8
Order = tuple[str, tuple[int, ...]]


def _address(raw: str) -> str:
    # Do not truncate a key or silently fix the first character of an alternative.
    return re.sub(r"[^a-z0-9]+", "_", transliterate(raw).lower()).strip("_")


def allocate_alternatives(
    primary: str, orders: Iterable[Order], reserved: set[str], *, suffix: str = "",
) -> list[str]:
    """Reserve a disjoint shortlist; primary addresses for all rows are reserved first."""
    variants = list(orders)
    # Clean orders first, then a single trailing character. A compact format
    # stays compact; offsets point to the ends of original template words.
    raw = (
        [address for address, _ in variants]
        + [address + ending for ending in ("1", "a", "b") for address, _ in variants]
        + [address[:at] + letter + address[at:]
           for letter in ("b", "a") for address, cuts in variants for at in cuts[:4]]
    )
    out: list[str] = []
    for item in raw:
        candidate = _address(item) + suffix
        if candidate == primary or candidate in reserved or not is_valid_username(candidate):
            continue
        reserved.add(candidate)
        out.append(candidate)
        if len(out) == MAX_ALTERNATIVES:
            break
    return out


def is_occupied(error: str) -> bool:
    """Only a confirmed naming conflict permits trying a different address."""
    value = error.casefold().strip()
    return (
        value in {"username_occupied", "usernameoccupiederror"}
        or value.startswith("username_occupied:")
        or "username is already taken" in value
        or "username is already occupied" in value
        or "имя пользователя уже занято" in value
    )


def saved_alternatives(selection: dict, primary: str, *, suffix: str = "") -> list[str]:
    """Read only valid, bounded candidates from the persisted own plan."""
    choices = selection.get("username_alternatives")
    raw = choices.get(primary) if isinstance(choices, dict) else None
    if not isinstance(raw, list):
        return []
    return list(dict.fromkeys(
        item for item in raw[:MAX_ALTERNATIVES]
        if isinstance(item, str) and item != primary and is_valid_username(item)
        and (not suffix or item.endswith(suffix))
        and (suffix != "bot" or not item.endswith("_bot"))
    ))
