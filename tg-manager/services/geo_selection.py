"""Bounded city catalogue requests and explicit resource-plan selection."""

from __future__ import annotations

from services.geo_data import GEO_PRESETS, query_preset_cities

MAX_SELECTION = 500


def catalogue_page(key: str, query) -> dict:
    """Validate HTTP filters before scanning the offline catalogue."""

    def number(name, default, maximum):
        value = query.get(name)
        if value in (None, ""):
            value = default
        try:
            if isinstance(value, bool):
                raise TypeError
            parsed = int(value)
        except (TypeError, ValueError):
            raise ValueError(f"Неверное значение {name}") from None
        if parsed < 0 or parsed > maximum:
            raise ValueError(f"Недопустимое значение {name}")
        return parsed

    filters = {}
    for param, field in [
        ("q", "search"),
        ("country_code", "country_code"),
        ("region", "region"),
        ("admin_level", "admin_level"),
        ("timezone", "timezone"),
    ]:
        value = str(query.get(param, "")).strip()
        if len(value) > 200:
            raise ValueError(f"Слишком длинное значение {param}")
        filters[field] = value
    minimum = number("min_population", 0, 2_000_000_000)
    maximum = (
        number("max_population", 0, 2_000_000_000)
        if query.get("max_population") not in (None, "")
        else None
    )
    if maximum is not None and minimum > maximum:
        raise ValueError("Минимальное население больше максимального")
    sort = query.get("sort", "population")
    if sort not in ("population", "name"):
        raise ValueError("Неверная сортировка")
    from services.geo_channel_rollout import MAX_ROLLOUT_TARGETS

    take = number("take", 0, MAX_ROLLOUT_TARGETS)
    if take:
        return query_preset_cities(
            key, **filters, min_population=minimum, max_population=maximum, sort=sort,
            limit=take, selection_ids=True,
        )
    limit = number("limit", 100, 100)
    if not limit:
        raise ValueError("Размер страницы должен быть положительным")
    source_total = len(GEO_PRESETS[key]["cities"])
    offset = number("offset", 0, max(source_total, 1))
    result = query_preset_cities(
        key,
        **filters,
        min_population=minimum,
        max_population=maximum,
        sort=sort,
        offset=offset,
        limit=limit,
    )
    result["cities"] = [
        {k: v for k, v in city.items() if k != "aliases"} for city in result["cities"]
    ]
    return {
        **result,
        "key": key,
        "source_total": source_total,
        "filtered_total": result["total"],
        "max_selection": MAX_SELECTION,
    }


def resolve_selection(key: str, selected=None, *, explicit=False, maximum=None) -> list[dict]:
    """Resolve trusted source records, rejecting implicit mass/ambiguous selection."""
    if not isinstance(explicit, bool):
        raise ValueError("Неверный признак явного выбора городов")  # noqa: TRY004 — HTTP validation contract
    cities = GEO_PRESETS[key]["cities"]
    if selected is None:
        selected = []
    if not isinstance(selected, list) or any(
        not isinstance(s, str) or not s.strip() for s in selected
    ):
        raise ValueError("Передайте список идентификаторов выбранных городов")
    if not selected:
        if explicit or len(cities) > MAX_SELECTION:
            raise ValueError("Выберите города: пустой выбор не запускает весь каталог")
        return list(cities)
    cap = MAX_SELECTION if maximum is None else maximum
    if len(selected) > cap:
        raise ValueError(f"Выберите не более {cap} городов")
    wanted = {s.strip().casefold() for s in selected}
    if len(wanted) != len(selected):
        raise ValueError("В списке есть повторяющиеся города")
    matches = {s: [] for s in wanted}
    for city in cities:
        aliases = {
            str(city.get(k, "")).casefold() for k in ("city_id", "city_slug", "city")
        }
        for value in wanted.intersection(aliases):
            matches[value].append(city)
    result = []
    seen = set()
    for value in selected:
        found = matches[value.strip().casefold()]
        if len(found) != 1:
            raise ValueError(
                "Город не найден или название неоднозначно: выберите его из каталога"
            )
        city = found[0]
        identity = city.get("city_id") or (
            city.get("country_code"),
            city.get("city_slug"),
        )
        if identity in seen:
            raise ValueError("Один город выбран несколько раз")
        seen.add(identity)
        result.append(city)
    return result
