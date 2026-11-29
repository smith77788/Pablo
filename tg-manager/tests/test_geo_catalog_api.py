"""Catalogue pagination and resource-plan selection safety regressions."""

import pytest
from services.geo_data import GEO_PRESETS
from services.geo_selection import catalogue_page, resolve_selection


def test_catalogue_bounded_page_with_exact_counts():
    page = catalogue_page("russia", {"limit": "7", "min_population": ""})
    assert len(page["cities"]) == 7
    assert page["source_total"] > 5000
    assert page["filtered_total"] == page["total"] == page["source_total"]
    assert page["next_offset"] == 7
    assert "aliases" not in page["cities"][0]
    second = catalogue_page("russia", {"limit": "7", "offset": "7"})
    assert {c["city_id"] for c in page["cities"]}.isdisjoint(
        c["city_id"] for c in second["cities"]
    )


@pytest.mark.parametrize(
    "filters",
    [
        {"limit": "0"},
        {"limit": "101"},
        {"offset": "-1"},
        {"offset": "999999999"},
        {"min_population": "bad"},
        {"min_population": "9", "max_population": "1"},
        {"q": "x" * 201},
        {"sort": "invalid"},
    ],
)
def test_invalid_filters_rejected(filters):
    with pytest.raises(ValueError):
        catalogue_page("russia", filters)


def test_selection_round_trip_uses_canonical_records():
    city = catalogue_page("russia", {"q": "Вязьма"})["cities"][0]
    selected = resolve_selection("russia", [city["city_id"]], explicit=True)
    assert selected[0]["city_id"] == city["city_id"]
    assert selected[0]["city_slug"] == city["city_slug"]


@pytest.mark.parametrize(
    "selected,explicit",
    [
        ([], True),
        (None, True),
        ([], False),
        (["unknown-id"], True),
        ("moscow", True),
        ([None], True),
        ([""], True),
        (["moscow", "moscow"], True),
        ([], "false"),
        (["moscow", "Moscow"], True),
        (["x"] * 501, True),
    ],
)
def test_unsafe_selections_rejected(selected, explicit):
    with pytest.raises(ValueError):
        resolve_selection("russia", selected, explicit=explicit)


def test_legacy_small_preset_and_slug_still_work():
    assert len(resolve_selection("tier1")) == len(GEO_PRESETS["tier1"]["cities"])
    assert resolve_selection("russia", ["moscow"])[0]["city_slug"] == "moscow"


def test_ambiguous_names_and_duplicate_aliases_rejected(monkeypatch):
    monkeypatch.setitem(
        GEO_PRESETS,
        "test",
        {
            "cities": [
                {"city": "Same", "city_id": "gn:1", "city_slug": "same_1"},
                {"city": "Same", "city_id": "gn:2", "city_slug": "same_2"},
            ]
        },
    )
    with pytest.raises(ValueError, match="неоднозначно"):
        resolve_selection("test", ["Same"], explicit=True)
    with pytest.raises(ValueError, match="несколько раз"):
        resolve_selection("test", ["gn:1", "same_1"], explicit=True)
    assert len(resolve_selection("test", ["gn:2"], explicit=True)) == 1


def test_http_catalogue_and_creation_reject_unsafe_selection(monkeypatch):
    import asyncio
    import json

    from services import mini_app_api as api

    from tests.test_geo_va_miniapp import _Pool, _Request, _route

    monkeypatch.setattr(api, "_get_uid", lambda request: 414141)
    pool = _Pool()
    request = _Request()
    request.rel_url.query = {"cities": "russia", "limit": "3", "min_population": ""}
    response = asyncio.run(_route(pool, "GET", "/api/miniapp/geo_presets")(request))
    assert response.status == 200
    assert len(json.loads(response.body)["cities"]) == 3
    request.rel_url.query["limit"] = "100000"
    assert (
        asyncio.run(_route(pool, "GET", "/api/miniapp/geo_presets")(request)).status
        == 400
    )
    for selection in ([], ["does-not-exist"]):
        body = {
            "asset_type": "channel",
            "name_pattern": "Новости {{CITY_NAME}}",
            "geo_preset": "russia",
            "preset_cities": selection,
            "geo_selection_explicit": True,
        }
        response = asyncio.run(
            _route(pool, "POST", "/api/miniapp/global_presence")(_Request(body))
        )
        assert response.status == 400
    assert not pool.calls


def test_http_create_selected_city_preserves_source_identity(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock, patch

    from services import mini_app_api as api

    from tests.test_geo_va_miniapp import _Pool, _Request, _route

    monkeypatch.setattr(api, "_get_uid", lambda request: 414141)
    city = catalogue_page("russia", {"q": "Вязьма"})["cities"][0]
    body = {
        "asset_type": "channel",
        "name_pattern": "Новости {{CITY_NAME}}",
        "geo_preset": "russia",
        "preset_cities": [city["city_id"]],
        "geo_selection_explicit": True,
        "account_ids": [7],
    }
    door = AsyncMock(return_value=(93, False))
    with patch("database.db.find_or_create_global_presence_plan", new=door):
        response = asyncio.run(
            _route(_Pool(), "POST", "/api/miniapp/global_presence")(_Request(body))
        )
    assert response.status == 200
    assert len(door.await_args.kwargs["targets"]) == 1
