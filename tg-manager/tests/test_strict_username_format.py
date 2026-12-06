import pytest

from services.strict_username_format import UsernameFormatError, exact_username_plan


def test_keeps_manual_prefix_separator_and_numeric_width():
    rows = [{"CITY_SLUG": "kyiv", "COUNTRY_CODE": "UA", "INDEX": 7},
            {"CITY_SLUG": "lviv", "COUNTRY_CODE": "UA", "INDEX": 103}]
    pattern = "@Brand_{{COUNTRY_CODE}}_{{CITY_SLUG}}_{{INDEX:03}}"
    assert exact_username_plan(pattern, rows) == ["Brand_UA_kyiv_007", "Brand_UA_lviv_103"]


def test_same_geo_slug_different_public_index_does_not_edit_the_format():
    pattern = "Brand_{{CITY_SLUG}}_{{INDEX}}"
    rows = [{"CITY_SLUG": "kyiv", "INDEX": i} for i in (1, 2)]
    assert exact_username_plan(pattern, rows) == ["Brand_kyiv_1", "Brand_kyiv_2"]


def test_case_insensitive_duplicates_are_a_conflict_not_a_new_name():
    rows = [{"CITY_SLUG": "Kyiv"}, {"CITY_SLUG": "kyiv"}]
    with pytest.raises(UsernameFormatError) as captured:
        exact_username_plan("Brand_{{CITY_SLUG}}", rows)
    assert (captured.value.code, captured.value.row, captured.value.other_row) == ("duplicate", 2, 1)


@pytest.mark.parametrize("pattern, expected", [
    ("{{UNKNOWN}}", "template"),
    ("{{CITY_SLUG:03}}", "template"),
    ("Brand-01", "template"),
    ("Brand_{{CITY_SLUG}}", "field"),
    ("Brand_{{INDEX}}", "field"),
    ("Brand__name", "invalid"),
    ("A" * 33, "invalid"),
    ("A1", "invalid"),
    ("1Brand", "invalid"),
])
def test_reports_invalid_patterns_without_rewriting(pattern, expected):
    with pytest.raises(UsernameFormatError) as captured:
        exact_username_plan(pattern, [{}])
    assert captured.value.code == expected


def test_bot_suffix_must_be_literal_and_is_never_appended():
    with pytest.raises(UsernameFormatError) as captured:
        exact_username_plan("Brand_Zone", [{}], for_bot=True)
    assert captured.value.code == "bot_suffix"
    assert exact_username_plan("Brand_ZoneBot", [{}], for_bot=True) == ["Brand_ZoneBot"]


def test_geo_keeps_the_explicit_format_and_order_in_its_persisted_plan():
    from services.presence_planner import build_targets

    geos = [{"city": "Kyiv", "city_slug": "kyiv", "country_code": "UA"},
            {"city": "Lviv", "city_slug": "lviv", "country_code": "UA"}]
    targets = build_targets(geos, "channel", "Сеть {{CITY}}",
                            "Brand_{{CITY_SLUG}}_{{INDEX:02}}", [7],
                            per_city=2, username_exact=True)
    assert [t["planned_username"] for t in targets] == [
        "Brand_kyiv_01", "Brand_kyiv_02", "Brand_lviv_03", "Brand_lviv_04",
    ]
    with pytest.raises(UsernameFormatError, match="одинаковый"):
        build_targets(geos, "channel", "Сеть {{CITY}}", "Brand_{{CITY_SLUG}}", [7],
                      per_city=2, username_exact=True)


@pytest.mark.asyncio
async def test_factory_preview_matches_enqueued_exact_addresses_and_blocks_conflict(monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from services import mini_app_api, operation_bus
    from services.mini_app_auth import make_token

    auth = {"Authorization": "Bearer " + make_token(38, "1:synthetic-username-plan")}
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda req: 38 if req.headers.get("Authorization") == auth["Authorization"] else None)
    queued = []

    async def accounts(pool, sql, owner, ids):
        assert owner == 38 and ids == [7, 8]
        return [{"id":7}, {"id":8}]

    async def submit(pool, owner, op_type, params, **kwargs):
        assert (owner, op_type, kwargs["total_items"]) == (38, "bulk_create_channels", 4)
        queued.append(params)
        return 17

    monkeypatch.setattr(mini_app_api, "_safe_fetch", accounts)
    monkeypatch.setattr(operation_bus, "submit", submit)
    app = web.Application()
    mini_app_api.setup_routes(app, None)
    payload = {"title":"Сеть", "channel_count":2, "account_ids":[7,8],
               "username_exact":True, "username_template":"Brand_{{INDEX:02}}"}
    async with TestClient(TestServer(app)) as c:
        preview = await c.post("/api/miniapp/factory/name_preview", headers=auth,
                               json={**payload, "exact_count":4})
        assert preview.status == 200, await preview.text()
        visible = [row["username"] for row in (await preview.json())["items"] if row["username"]]
        assert (await c.post("/api/miniapp/channels/bulk_create", headers=auth,
                             json={**payload, "username_template":"Brand_Same"})).status == 400
        assert (await c.post("/api/miniapp/channels/bulk_create", headers=auth,
                             json={**payload, "engage_count":1})).status == 400
        assert queued == []
        r = await c.post("/api/miniapp/channels/bulk_create", headers=auth, json=payload)
        assert r.status == 200, await r.text()
        assert [f"@{name}" for name in queued[0]["strict_usernames"]] == visible
        assert visible == ["@Brand_01", "@Brand_02", "@Brand_03", "@Brand_04"]
