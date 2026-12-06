"""Read-only search, facets and pagination regressions for the city catalogue."""

import heapq

import pytest

from services.geo_catalog import query_cities
from services.geo_data import query_preset_cities
from services.geo_selection import catalogue_page


def test_english_country_names_and_city_country_qualifiers_are_searchable():
    assert catalogue_page("country_ua", {"q": "Ukraine", "limit": "1"})["filtered_total"] > 5000
    assert catalogue_page("country_us", {"q": "United States", "limit": "1"})["filtered_total"] > 20000
    combined = catalogue_page("country_it", {"q": "Turin, Italy", "limit": "4"})
    assert combined["cities"][0]["city"] == "Turin"
    assert all(row["country_code"] == "it" for row in combined["cities"])


def test_missing_names_do_not_match_the_python_none_sentinel():
    cities = [{"city": "Bergen", "city_slug": "bergen", "aliases": [None]}]
    assert query_cities(cities, search="none")["total"] == 0


def test_homonymous_regions_have_country_scoped_selectable_keys():
    page = catalogue_page("world", {"q": "la rioja", "limit": "1"})
    facets = {entry["key"]: entry for entry in page["facets"]["regions"]}
    assert {"AR.12", "ES.27"} <= facets.keys()
    assert facets["AR.12"]["label"] != facets["ES.27"]["label"]
    for key, expected in (("AR.12", "ar"), ("ES.27", "es")):
        filtered = catalogue_page("world", {"region": key, "limit": "10"})
        assert filtered["cities"] and {row["country_code"] for row in filtered["cities"]} == {expected}
        assert filtered["filtered_total"] == facets[key]["count"]
    # Old externally supplied name filters continue to return the same set.
    mixed = catalogue_page("world", {"region": "La Rioja", "limit": "1"})
    assert mixed["filtered_total"] == facets["AR.12"]["count"] + facets["ES.27"]["count"]


def test_country_code_validation_and_normalisation():
    assert query_preset_cities("world", country_code="  UA  ", limit=1)["cities"][0]["country_code"] == "ua"
    assert query_preset_cities("world", country_code="zz", limit=1)["total"] == 0
    with pytest.raises(ValueError, match="Код страны"):
        catalogue_page("world", {"country_code": "Ukraine"})


def test_tail_pagination_exact_counts_small_heap_and_empty_page(monkeypatch):
    head, tail = heapq.nsmallest, heapq.nlargest
    sizes = []

    def sample(fn, n, values):
        sizes.append(n)
        return fn(n, values)

    monkeypatch.setattr(heapq, "nsmallest", lambda n, it: sample(head, n, it))
    monkeypatch.setattr(heapq, "nlargest", lambda n, it: sample(tail, n, it))
    cities = [
        {"city": f"City {i:03d}", "city_id": f"gn:{i}", "city_slug": f"row_{i}",
         "region": "East" if i >= 50 else "West", "region_code": "XX.1" if i >= 50 else "XX.2",
         "population": i}
        for i in range(100)
    ]
    page = query_cities(cities, offset=95, limit=3)
    assert [r["population"] for r in page["cities"]] == [4, 3, 2]
    assert page["total"] == 100 and page["next_offset"] == 98
    assert max(sizes) <= 5  # a head heap of 98 rows is unnecessary
    sizes.clear()
    empty = query_cities(cities, offset=100, limit=3)
    assert empty["cities"] == [] and empty["total"] == 100
    assert empty["next_offset"] is None and not sizes
    page = query_cities(cities, min_population=3, offset=95, limit=3, selection_ids=True)
    assert [r["city_id"] for r in page["cities"]] == ["gn:4", "gn:3"]
    assert page["total"] == 97


def test_precise_region_loads_only_its_country_shard(monkeypatch):
    from services import geo_catalog

    reads = []
    original = geo_catalog._country

    def track(country):
        reads.append(country)
        return original(country)

    monkeypatch.setattr(geo_catalog, "_country", track)
    page = catalogue_page("world", {"region": "AR.12", "limit": "2"})
    assert page["filtered_total"] > 2
    assert {row["region_code"] for row in page["cities"]} == {"AR.12"}
    assert set(reads) == {"ar"}  # not all 246 world shards
    reads.clear()
    assert catalogue_page("world", {"region": "AR.12", "country_code": "es"})["cities"] == []
    assert reads == []


def test_pages_are_equivalent_to_reference_sort_with_filters():
    cities = [
        {"city": f"Town {100+i*7%37}", "city_id": f"gn:{i}", "city_slug": f"town_{i}",
         "country_code": "pl" if i % 2 else "ua",
         "population": 0 if i % 3 else i * 10}
        for i in range(37)
    ]
    for sort in ("name", "population"):
        for code in ("", "pl", "ua", "zz"):
            source = [r for r in cities if not code or r["country_code"] == code]
            key = lambda r: (r["city"], r["city_id"])
            if sort == "population":
                ranked = sorted(source, key=lambda r: (-r["population"], *key(r)))
            else:
                ranked = sorted(source, key=key)
            for offset in range(len(cities) + 1):
                for limit in (1, 3, 13):
                    page = query_cities(cities, country_code=code, sort=sort, offset=offset, limit=limit)
                    assert page["cities"] == ranked[offset:offset + limit]
                    assert page["total"] == len(ranked)
