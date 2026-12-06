"""Offline, country-sharded GeoNames city catalogue (CC BY 4.0).

Only the small manifest is loaded on import. Country decompression is bounded by
an eight-country LRU; callers receive copies so request mutations cannot poison it.
"""

from __future__ import annotations

import gzip
import json
import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path

DATA = Path(__file__).with_name("data") / "geo"
MANIFEST = (
    json.loads((DATA / "manifest.json").read_text())
    if (DATA / "manifest.json").exists()
    else {"countries": {}}
)
COUNTRIES = MANIFEST["countries"]


@lru_cache(maxsize=8)
def _country(code):
    return json.loads(gzip.decompress((DATA / f"{code}.json.gz").read_bytes()))


class CityCollection(Sequence):
    """Lazy immutable collection interface; records returned are independent dicts."""

    def __init__(self, countries, ids=None, extras=()):
        self.countries = tuple(c for c in countries if c in COUNTRIES)
        self.ids = frozenset(ids) if ids is not None else None
        self.extras = tuple(_copy_city(c) for c in extras)
        self.count = (
            len(self.ids)
            if self.ids is not None
            else sum(COUNTRIES[c]["count"] for c in self.countries)
        ) + len(self.extras)

    def __len__(self):
        return self.count

    def _records(self):
        """Read-only scan for internal filtering, never returned to callers."""
        for code in self.countries:
            for row in _country(code):
                if self.ids is None or row["city_id"] in self.ids:
                    yield row
        yield from self.extras

    def __iter__(self):
        return (_copy_city(row) for row in self._records())

    def __getitem__(self, index):
        if isinstance(index, slice):
            return list(self)[index]
        if index < 0:
            index += len(self)
        if index < 0 or index >= len(self):
            raise IndexError(index)
        for pos, row in enumerate(self):
            if pos == index:
                return row
        raise IndexError(index)


def install_presets(presets):
    if not COUNTRIES:
        return
    legacy_records = {
        (row["country_code"], row["city_slug"]): row
        for row in MANIFEST.get("legacy_records", [])
    }
    for key in ("eu_capitals", "world_capitals", "tier1"):
        presets[key]["cities"] = [
            {**legacy_records.get((row["country_code"], row["city_slug"]), {}), **row}
            for row in presets[key]["cities"]
        ]
    groups = {
        "russia": ["ru"],
        "ukraine": ["ua"],
        "belarus": ["by"],
        "dach": ["de", "at", "ch"],
        "cis": ["ru", "ua", "by", "kz"],
        "latam": [
            c
            for c, m in COUNTRIES.items()
            if m["continent"] == "SA"
            or c
            in {"mx", "gt", "bz", "hn", "sv", "ni", "cr", "pa", "cu", "do", "ht", "pr"}
        ],
    }
    for key, codes in groups.items():
        cities = CityCollection(codes)
        presets[key] = {**presets[key], "cities": cities, "count": len(cities)}
    world = CityCollection(sorted(COUNTRIES))
    presets["world"] = {
        "label": "🌐 Мировой каталог",
        "cities": world,
        "count": len(world),
    }
    for code, meta in sorted(COUNTRIES.items(), key=lambda item: item[1]["native"]):
        cities = CityCollection([code])
        presets[f"country_{code}"] = {
            "label": meta["native"],
            "country_code": code,
            "cities": cities,
            "count": len(cities),
        }
    for key, europe in [("eu_capitals", True), ("world_capitals", False)]:
        codes = [
            c for c, m in COUNTRIES.items() if not europe or m["continent"] == "EU"
        ]
        # Preserve original curated entries, supplementing actual source capitals.
        legacy = list(presets[key]["cities"])
        legacy_keys = {(c["country_code"], c["city_slug"]) for c in legacy}
        actual = [
            row for code in codes for row in COUNTRIES[code].get("capital_records", [])
        ]
        extras = [
            r for r in actual if (r["country_code"], r["city_slug"]) not in legacy_keys
        ]
        merged = legacy + extras
        presets[key] = {**presets[key], "cities": merged, "count": len(merged)}


def _normal(value):
    if not isinstance(value, str):
        return ""
    return "".join(
        c
        for c in unicodedata.normalize("NFKD", value.casefold().replace("ё", "е"))
        if not unicodedata.combining(c)
    )


def _copy_city(row):
    return {**row, **({"aliases": list(row["aliases"] or ())} if "aliases" in row else {})}


def _city_id(row):
    return row.get("city_id") or row["city_slug"]


def _region_key(row):
    if code := row.get("region_code"):
        return code
    if region := row.get("region"):
        return f"legacy:{row.get('country_code', '')}:{region}"
    return ""


def _text_filter(value, name):
    if not isinstance(value, str):
        raise ValueError(f"Неверное значение {name}")
    value = value.strip()
    if len(value) > 200:
        raise ValueError(f"Слишком длинное значение {name}")
    return value


def query_cities(
    cities,
    *,
    search="",
    country_code="",
    region="",
    admin_level="",
    min_population=0,
    max_population=None,
    timezone="",
    sort="population",
    offset=0,
    limit=100,
    selection_ids=False,
):
    import heapq

    query = _normal(_text_filter(search, "поиска"))
    country_code = _text_filter(country_code, "страны").lower()
    if country_code and not (
        len(country_code) == 2 and country_code.isascii() and country_code.isalpha()
    ):
        raise ValueError("Код страны должен состоять из двух латинских букв")
    region_raw = _text_filter(region, "региона")
    region = _normal(region_raw)
    code_filter = re.fullmatch(r"([a-zA-Z]{2})\.[a-zA-Z0-9_-]+", region_raw)
    code_country = code_filter.group(1).lower() if code_filter else ""
    admin_level = _text_filter(admin_level, "типа населённого пункта").upper()
    timezone = _text_filter(timezone, "часового пояса")
    if sort not in ("population", "name"):
        raise ValueError("Неверная сортировка")
    if max_population is not None and min_population > max_population:
        raise ValueError("Минимальное население больше максимального")
    # One comma is the traditional city/region/country qualification. Keep
    # ordinary phrases as one search term and require every qualifier to match.
    terms = tuple(part.strip() for part in query.split(",") if part.strip())
    if len(terms) <= 1:
        terms = (terms[0] if terms else query,)
    offset = max(0, int(offset))
    if selection_ids:
        from services.geo_channel_rollout import MAX_ROLLOUT_TARGETS

        limit = max(1, min(MAX_ROLLOUT_TARGETS, int(limit)))
    else:
        limit = max(1, min(500, int(limit)))
    counts = {
        name: Counter()
        for name in ("countries", "regions", "timezones", "admin_levels")
    }
    total = 0
    region_labels = {}
    shard_code = country_code or code_country
    if shard_code and isinstance(cities, CityCollection):
        cities = CityCollection(
            [c for c in cities.countries if c == shard_code and (not code_country or c == code_country)],
            ids=cities.ids,
            # Extras are independent catalogue rows; still apply the normal
            # predicate instead of assuming their region codes are canonical.
            extras=[
                row for row in cities.extras
                if not country_code or row.get("country_code") == country_code
            ],
        )
    source_total = len(cities)

    def has_search_match(city):
        fields = (
            city.get("city"), city.get("city_native"), city.get("region"),
            city.get("region_native"), city.get("district"),
            city.get("district_native"), city.get("country"),
            city.get("country_native"), *(city.get("aliases") or ()),
        )
        if len(terms) == 1:
            return any(terms[0] in _normal(value) for value in fields if value)
        missing = set(terms)
        for value in fields:
            if value:
                normalized = _normal(value)
                missing = {part for part in missing if part not in normalized}
                if not missing:
                    return True
        return False

    def matching():
        nonlocal total
        records = cities._records() if isinstance(cities, CityCollection) else cities
        for city in records:
            code = city.get("country_code")
            if country_code and code != country_code:
                continue
            if code_filter:
                if region != _normal(city.get("region_code")):
                    continue
            elif region and all(
                region != _normal(value)
                for value in (_region_key(city), city.get("region"), city.get("region_native"))
            ):
                continue
            if admin_level and city.get("admin_level") != admin_level:
                continue
            if timezone and city.get("timezone") != timezone:
                continue
            pop = city.get("population")
            if min_population and (pop is None or pop < min_population):
                continue
            if max_population is not None and (pop is None or pop > max_population):
                continue
            if query and not has_search_match(city):
                continue
            total += 1
            if not selection_ids:
                for name, field in [
                    ("countries", "country_code"),
                    ("timezones", "timezone"),
                    ("admin_levels", "admin_level"),
                ]:
                    if value := city.get(field):
                        counts[name][value] += 1
                if region_key := _region_key(city):
                    counts["regions"][region_key] += 1
                    region_labels.setdefault(
                        region_key,
                        (city.get("region_native") or city.get("region") or region_key,
                         code, city.get("country_native") or city.get("country") or code),
                    )
            yield city

    if sort == "name":
        key = lambda c: (
            _normal(c.get("city_native") or c["city"]),
            _city_id(c),
        )
    else:
        key = lambda c: (
            -(c.get("population") or 0),
            _normal(c["city"]),
            _city_id(c),
        )
    # Store compact keys/IDs, never full city dictionaries or aliases. At
    # the end of a catalogue, use the smaller tail heap and still count every
    # matching row for totals and facets. Beyond the end, don't sort at all.
    candidates = (
        (
            key(city),
            city.get("country_code", ""),
            _city_id(city),
            (city.get("city_native") or city["city"]) if selection_ids else "",
        )
        for city in matching()
    )
    remaining = source_total - offset
    if remaining <= 0:
        for _ in matching():
            pass
        page = []
    elif remaining < offset + limit:
        tail = heapq.nlargest(remaining, candidates)
        end = total - offset
        page = list(reversed(tail[max(0, end - limit) : end])) if end > 0 else []
    else:
        page = heapq.nsmallest(offset + limit, candidates)[offset : offset + limit]
    if selection_ids:
        return {"cities": [{"city_id": item[2], "city": item[3]} for item in page], "total": total}
    wanted = {(item[1], item[2]) for item in page}
    resolved = {}
    if isinstance(cities, CityCollection):
        for code in dict.fromkeys(item[1] for item in page if item[1] in cities.countries):
            for row in _country(code):
                if (identity := (code, _city_id(row))) in wanted:
                    resolved[identity] = _copy_city(row)
        rows = cities.extras
    else:
        rows = cities if wanted else ()
    for row in rows:
        if (identity := (row.get("country_code", ""), _city_id(row))) in wanted:
            resolved[identity] = _copy_city(row)
    selected = [resolved[item[1], item[2]] for item in page]

    # Distinguish same-named regions across countries, and when even the
    # country is the same (e.g. Minsk), preserve a visible code difference.
    label_counts = Counter((_normal(label), code) for label, code, _ in region_labels.values())

    def facet_label(name, value):
        if name == "countries":
            return COUNTRIES.get(value, {}).get("native", value)
        if name != "regions":
            return value
        label, code, country_label = region_labels[value]
        if len(counts["countries"]) > 1 and country_label:
            label_with_country = f"{label} · {country_label}"
        else:
            label_with_country = label
        return (
            f"{label_with_country} ({value})"
            if label_counts[_normal(label), code] > 1 else label_with_country
        )

    facets = {
        name: [
            {"key": value, "label": facet_label(name, value), "count": count}
            for value, count in sorted(counter.items())
        ]
        for name, counter in counts.items()
    }
    return {
        "cities": selected,
        "total": total,
        "offset": offset,
        "limit": limit,
        "next_offset": offset + limit if offset + limit < total else None,
        "facets": facets,
    }
