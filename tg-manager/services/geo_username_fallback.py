"""Bounded, deterministic suggestions for an occupied address in an owned geo plan."""
from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from itertools import chain

from services.username_engine import is_valid_username, transliterate

MAX_ALTERNATIVES = 8
Order = tuple[str, tuple[int, ...]]


def _address(raw: str) -> str:
    # Do not truncate a key or silently fix the first character of an alternative.
    return re.sub(r"[^a-z0-9]+", "_", transliterate(raw).lower()).strip("_")


def single_character_candidates(orders: Iterable[Order], *, suffix: str = "",
                                alphabet: str = "1abcdefghijklmnopqrstuvwxyz234567890") -> Iterator[str]:
    """Add exactly one character, without changing the separators or clipping a keyword."""
    variants = list(orders)
    for letter in alphabet:
        for address, _ in variants:
            yield _address(address + letter) + suffix
        # Keep the first short endings ahead of internal variations.
        if letter == "a":
            continue
        internal = ("b", "a") if letter == "b" else (letter,)
        for char in internal:
            for address, cuts in variants:
                for at in cuts[:4]:
                    yield _address(address[:at] + char + address[at:]) + suffix


def allocate_alternatives(
    primary: str, orders: Iterable[Order], reserved: set[str], *, suffix: str = "",
) -> list[str]:
    """Reserve a disjoint shortlist; primary addresses for all rows are reserved first."""
    variants = list(orders)
    candidates = chain(
        (_address(address) + suffix for address, _ in variants),
        single_character_candidates(variants, suffix=suffix, alphabet="1ab"),
    )
    out: list[str] = []
    for candidate in candidates:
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
