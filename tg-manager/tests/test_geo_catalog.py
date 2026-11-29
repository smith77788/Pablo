"""Offline catalogue coverage and stable, paginated selection contracts."""

from services import geo_data as geo
from services.geo_catalog import MANIFEST, CityCollection, _country


def test_world_country_filter_reads_only_requested_country(monkeypatch):
    from services import geo_catalog
    seen = []
    original = geo_catalog._country

    def read(code):
        seen.append(code)
        return original(code)

    monkeypatch.setattr(geo_catalog, '_country', read)
    page = geo.query_preset_cities('world', country_code='ru', search='Вязьма')
    assert page['total'] > 0
    assert set(seen) == {'ru'}


def test_country_catalogue_covers_small_russian_district_centres():
    assert len(geo.GEO_PRESETS["russia"]["cities"]) > 4000
    assert len(geo.GEO_PRESETS["world"]["cities"]) > 200000
    for name in ["Вязьма", "Урюпинск", "Торопец"]:
        result = geo.query_preset_cities("russia", search=name)
        assert result["total"] > 0, name
        assert all(c["country_code"] == "ru" for c in result["cities"])
        assert any(c["city_native"] == name for c in result["cities"])


def test_catalogue_country_shards_and_source_license():
    assert MANIFEST["license"] == "CC BY 4.0"
    assert len(MANIFEST["countries"]) > 200
    for code in ("ru", "ua", "by", "de", "br", "in", "cn", "za"):
        cities = geo.GEO_PRESETS[f"country_{code}"]["cities"]
        assert isinstance(cities, CityCollection)
        assert len(cities) > 30
    assert _country.cache_info().maxsize == 8


def test_legacy_slug_and_metadata_preserved():
    row = next(
        c for c in geo.GEO_PRESETS["russia"]["cities"] if c["city_slug"] == "moscow"
    )
    assert row["city_native"] == "Москва"
    assert row["timezone"] == "Europe/Moscow"
    assert row["region"] == "Moscow"
    assert row["population"] == geo.city_population("moscow")
    assert row["city_id"].startswith("gn:")
    assert geo.filter_preset_cities("russia", [row["city_id"]]) == [row]


def test_homonymous_towns_have_distinct_ids_and_slugs():
    result = geo.query_preset_cities("country_us", search="Springfield", limit=500)
    rows = [r for r in result["cities"] if r["city"] == "Springfield"]
    assert len(rows) > 5
    assert len({r["city_id"] for r in rows}) == len(rows)
    assert len({r["city_slug"] for r in rows}) == len(rows)


def test_search_filters_pagination_and_unknown_population():
    all_rows = geo.query_preset_cities("russia", min_population=100000, limit=3)
    page2 = geo.query_preset_cities("russia", min_population=100000, offset=3, limit=3)
    assert all_rows["next_offset"] == 3
    assert all_rows["total"] == page2["total"] > 6
    assert not (
        {r["city_id"] for r in all_rows["cities"]}
        & {r["city_id"] for r in page2["cities"]}
    )
    assert all(r["population"] >= 100000 for r in page2["cities"])
    assert geo.query_preset_cities("unknown")["total"] == 0
    regional = geo.query_preset_cities("russia", admin_level="PPLA2", limit=3)
    assert regional["total"] > 0
    assert all(r["admin_level"] == "PPLA2" for r in regional["cities"])


def test_cached_country_rows_are_isolated_from_callers():
    row = geo.GEO_PRESETS["russia"]["cities"][0]
    row["city"] = "changed"
    row["aliases"].append("changed")
    again = geo.GEO_PRESETS["russia"]["cities"][0]
    assert again["city"] != "changed"
    assert "changed" not in again["aliases"]


def test_unknown_population_is_not_fabricated_or_included_by_threshold():
    unknown = next(
        c for c in geo.GEO_PRESETS["ukraine"]["cities"] if c["population"] is None
    )
    page = geo.query_preset_cities(
        "ukraine", search=unknown["city"], min_population=1, limit=500
    )
    assert unknown["city_id"] not in {c["city_id"] for c in page["cities"]}
    enriched = geo.enrich_with_population([unknown])[0]
    assert enriched["population"] is None


def test_import_does_not_decompress_country_shards():
    import subprocess
    import sys

    output = subprocess.check_output(
        [
            sys.executable,
            "-c",
            "from services import geo_data; from services.geo_catalog import _country; print(_country.cache_info().misses)",
        ],
        text=True,
    )
    assert output.strip() == "0"
