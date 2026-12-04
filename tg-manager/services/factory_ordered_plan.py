"""Pure, bounded ordered naming for explicitly configured standalone factories."""
from __future__ import annotations

import random

from services.geo_username_fallback import (
    MAX_ALTERNATIVES, Order, _address, allocate_alternatives, single_character_candidates,
)
from services.presence_planner import _keyword_variants
from services.username_engine import is_valid_username


MAX_FACTORY_ORDERED_COUNT = 500


def _factory_templates(raw: str) -> list[str]:
    if "{" not in raw and "}" not in raw:
        return [raw]
    if "|" not in raw:
        raise ValueError("Для шаблона используйте варианты через | или выберите точный @")
    from services.spintax_service import expand_template
    from services.spintax_engine.errors import SpintaxError

    try:
        choices = list(dict.fromkeys(expand_template(raw, seed=seed).strip() for seed in range(12)))
    except (SpintaxError, RecursionError, ValueError) as exc:
        raise ValueError("Проверьте синтаксис вариантов шаблона") from exc
    if not choices or any("{" in value or "}" in value for value in choices):
        raise ValueError("Проверьте синтаксис вариантов шаблона")
    return [choice for choice in choices if choice]


def build_factory_name_plan(
    title: str, username_template: str, count: int, *, bot_suffix: str | None = None,
) -> list[dict]:
    """Build preview and launch rows identically, with no allocation side effects.

    Only an explicit @ template produces public addresses. A row keeps its
    primary and shortlist on restart; all primaries are reserved before any
    alternatives. A bot chooses its suffix independently of keyword order.
    """
    if type(count) is not int or not 1 <= count <= MAX_FACTORY_ORDERED_COUNT:
        raise ValueError(f"В плане с перестановкой должно быть от 1 до {MAX_FACTORY_ORDERED_COUNT} ресурсов")
    if bot_suffix not in (None, "bot", "_bot"):
        raise ValueError("Выберите окончание bot или _bot")

    title = title.strip()
    title_source = _factory_templates(title) if title else [""]
    title_quota = max(1, (count + len(title_source) - 1) // max(1, len(title_source)))
    titles = list(dict.fromkeys(
        name for source in title_source
        for name in _keyword_variants(source, {}, title_quota, random.Random(0))
    )) or [""]
    rows = [
        {"title": titles[i % len(titles)] + (f" №{i + 1}" if title and i >= len(titles) else ""),
         "username": None, "alternatives": []}
        for i in range(count)
    ]
    template = username_template.strip().lstrip("@")
    if not template:
        if bot_suffix:
            raise ValueError("Для бота укажите шаблон @адреса")
        return rows
    suffix = bot_suffix or ""
    variants = _factory_templates(template)
    orders: list[Order] = []
    quota = max(1, (count + MAX_ALTERNATIVES + len(variants) - 1) // max(1, len(variants)))
    for pattern in variants:
        if suffix and pattern.casefold().endswith("bot"):
            pattern = pattern[:-3].rstrip(" _+-")
        _keyword_variants(pattern, {}, quota, random.Random(0), order_parts=orders)
    source: dict[str, Order] = {}
    for order in orders:
        root = _address(order[0])
        address = root + suffix
        if root and is_valid_username(address):
            source.setdefault(address, order)
    if not source:
        raise ValueError("Не удалось составить допустимый @. Проверьте длину и ключи шаблона.")

    primary = list(source)[:count]
    reserved = set(primary)
    if len(primary) < count:
        for candidate in single_character_candidates(source.values(), suffix=suffix):
            if candidate not in reserved and is_valid_username(candidate):
                primary.append(candidate)
                reserved.add(candidate)
                if len(primary) == count:
                    break
    if len(primary) < count:
        raise ValueError(
            f"Шаблон даёт только {len(primary)} уникальных @ без длинных хвостов. "
            "Добавьте ключ, варианты через | или уменьшите количество ресурсов."
        )

    primaries = set(primary)
    originals = list(source.values())[:MAX_ALTERNATIVES]
    free_orders = [order for name, order in source.items() if name not in primaries][:MAX_ALTERNATIVES]
    for row, address in zip(rows, primary):
        own_order = source.get(address)
        row["username"] = address
        # A primary may already have one added character. Retry suggestions
        # must still derive from the original template, not the amended primary.
        retry_orders = [own_order, *free_orders] if own_order else originals
        row["alternatives"] = allocate_alternatives(
            address, retry_orders[:MAX_ALTERNATIVES], reserved, suffix=suffix,
        )
    return rows


def is_valid_factory_name_plan(rows, count: int) -> bool:
    """Validate the persisted plan before touching a resource."""

    if not isinstance(rows, list) or not 1 <= count <= MAX_FACTORY_ORDERED_COUNT or len(rows) != count:
        return False
    reserved = set()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("title"), str) or not row["title"]:
            return False
        options = row.get("alternatives")
        if not isinstance(options, list) or len(options) > 8:
            return False
        primary = row.get("username")
        if primary is None and options:
            return False
        for value in ([primary] if primary else []) + options:
            if not isinstance(value, str) or not is_valid_username(value) or value in reserved:
                return False
            reserved.add(value)
    return True
