"""Offline, country-sharded GeoNames city catalogue (CC BY 4.0).

Only the small manifest is loaded on import. Country decompression is bounded by
an eight-country LRU; callers receive copies so request mutations cannot poison it.
"""

from __future__ import annotations

import gzip
import json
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
        self.extras = tuple(dict(c) for c in extras)
        self.count = (
            len(self.ids)
            if self.ids is not None
            else sum(COUNTRIES[c]["count"] for c in self.countries)
        ) + len(self.extras)

    def __len__(self):
        return self.count

    def __iter__(self):
        for code in self.countries:
            for row in _country(code):
                if self.ids is None or row["city_id"] in self.ids:
                    yield {**row, "aliases": list(row.get("aliases", []))}
        for row in self.extras:
            yield dict(row)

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
    return "".join(
        c
        for c in unicodedata.normalize("NFKD", str(value).casefold().replace("ё", "е"))
        if not unicodedata.combining(c)
    )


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
    query = _normal(search).strip()
    import heapq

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
    if country_code and isinstance(cities, CityCollection):
        code = country_code.lower()
        cities = CityCollection(
            [c for c in cities.countries if c == code],
            ids=cities.ids,
            extras=[c for c in cities.extras if c.get("country_code") == code],
        )

    def matching():
        nonlocal total
        for city in cities:
            if country_code and city.get("country_code") != country_code.lower():
                continue
            if region and region not in (city.get("region"), city.get("region_code")):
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
            if query and not any(
                query in _normal(x)
                for x in [
                    city.get("city"),
                    city.get("city_native"),
                    city.get("region"),
                    city.get("region_native"),
                    city.get("district_native"),
                    city.get("country_native"),
                    *city.get("aliases", []),
                ]
            ):
                continue
            if city.get("region") and city.get("region_native"):
                region_labels[city["region"]] = city["region_native"]
            total += 1
            for name, field in [
                ("countries", "country_code"),
                ("regions", "region"),
                ("timezones", "timezone"),
                ("admin_levels", "admin_level"),
            ]:
                if city.get(field):
                    counts[name][city[field]] += 1
            yield city

    if sort == "name":
        key = lambda c: (
            _normal(c.get("city_native") or c["city"]),
            c.get("city_id", c["city_slug"]),
        )
    else:
        key = lambda c: (
            -(c.get("population") or 0),
            _normal(c["city"]),
            c.get("city_id", c["city_slug"]),
        )
    # The heap stores compact keys/IDs, never full city dictionaries or aliases.
    candidates = (
        (
            key(city),
            city.get("country_code", ""),
            city.get("city_id", city["city_slug"]),
            (city.get("city_native") or city["city"]) if selection_ids else "",
        )
        for city in matching()
    )
    page = heapq.nsmallest(offset + limit, candidates)[offset : offset + limit]
    if selection_ids:
        return {"cities": [{"city_id": item[2], "city": item[3]} for item in page], "total": total}
    wanted = {item[2] for item in page}
    resolved = {}
    if isinstance(cities, CityCollection):
        for code in dict.fromkeys(item[1] for item in page):
            for row in _country(code):
                if row.get("city_id", row["city_slug"]) in wanted:
                    resolved[row.get("city_id", row["city_slug"])] = {
                        **row,
                        "aliases": list(row.get("aliases", [])),
                    }
        for row in cities.extras:
            if row.get("city_id", row["city_slug"]) in wanted:
                resolved[row.get("city_id", row["city_slug"])] = dict(row)
    else:
        resolved = {
            row.get("city_id", row["city_slug"]): dict(row)
            for row in cities
            if row.get("city_id", row["city_slug"]) in wanted
        }
    selected = [resolved[item[2]] for item in page]
    facets = {}
    for name, counter in counts.items():
        facets[name] = [
            {
                "key": k,
                "label": COUNTRIES.get(k, {}).get("native", k)
                if name == "countries"
                else region_labels.get(k, k)
                if name == "regions"
                else k,
                "count": count,
            }
            for k, count in sorted(counter.items())
        ]
    return {
        "cities": selected,
        "total": total,
        "offset": offset,
        "limit": limit,
        "next_offset": offset + limit if offset + limit < total else None,
        "facets": facets,
    }
