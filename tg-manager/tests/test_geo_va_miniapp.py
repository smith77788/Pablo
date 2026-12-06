"""Global Presence Mini App creates and repairs VA-enabled networks."""

import asyncio
import json
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

import pytest
from aiohttp import web

from services import mini_app_api as api


OWNER = 414141


class _Pool:
    def __init__(self):
        self.calls = []
        self.plan = None

    @asynccontextmanager
    async def acquire(self):
        yield self

    @asynccontextmanager
    async def transaction(self, **options):
        yield

    async def fetch(self, query, *args):
        self.calls.append((query, args))
        return [{"id": 7}]

    async def fetchrow(self, query, *args):
        self.calls.append((query, args))
        if "AS active_id" in query:
            assert args == (OWNER, 93)
            return {"active_id": 204, "required": True, "active_name": "Отдел"}
        if "global_presence_plans" in query:
            return self.plan
        if "FROM operation_queue" in query:
            return None
        if "AS eligible" in query:
            return {"eligible": 2, "installed": 1, "enabled": 1}
        return {"total": 2, "done": 2, "with_avatar": 0, "with_username": 1, "applicable": 2}

    async def fetchval(self, query, *args):
        self.calls.append((query, args))
        return 93

    async def execute(self, query, *args):
        self.calls.append((query, args))
        return "OK"


class _Request:
    def __init__(self, body=None, plan_id="93"):
        self._body = body or {}
        self.match_info = {"plan_id": plan_id}
        self.headers = {}
        self.query = {}
        self.query_string = ""
        self.method = "POST"
        self.rel_url = type("Url", (), {"query": {}})()

    async def json(self):
        return self._body


def _route(pool, method, path):
    app = web.Application()
    api.setup_routes(app, pool)
    for route in app.router.routes():
        info = route.resource.get_info() if route.resource else {}
        candidate = info.get("path") or info.get("formatter") or ""
        if route.method == method and candidate == path:
            return route.handler
    raise AssertionError(f"Missing route: {method} {path}")


def _data(response):
    return json.loads(response.body.decode("utf-8"))


@pytest.fixture(autouse=True)
def _auth(monkeypatch):
    monkeypatch.setattr(api, "_get_uid", lambda request: OWNER)
    api._cache.clear()
    yield
    api._cache.clear()


def _cities(count):
    return "\n".join(f"Town{i}, Ukraine, ua, Kyiv, uk, Europe/Kyiv" for i in range(count))


def _payload(count):
    return {"asset_type": "channel", "name_pattern": "Новости {{CITY_NAME}}",
            "username_pattern": "news_{{CITY_SLUG}}", "custom_cities": _cities(count),
            "account_ids": [7],
            "virtual_admin": {"enabled": True, "topic": "Новости",
                              "lead_contact": "@main", "publish_mode": "review"}}


def test_create_keeps_all_500_targets_and_va_settings():
    # План создаётся через общую дверь (`find_or_create_global_presence_plan`):
    # своим INSERT мини-апп заводил второй план с теми же целями на каждое
    # повторное нажатие «создать». Поэтому стенд смотрит на аргументы двери,
    # а не на текст запроса.
    pool = _Pool()
    handler = _route(pool, "POST", "/api/miniapp/global_presence")
    door = AsyncMock(return_value=(93, False))
    with patch("database.db.find_or_create_global_presence_plan", new=door):
        response = asyncio.run(handler(_Request(_payload(500))))
    assert response.status == 200
    assert _data(response)["targets"] == 500
    kw = door.await_args.kwargs
    assert len(kw["targets"]) == 500
    assert kw["geo_selection"]["count"] == 500
    assert kw["geo_selection"]["virtual_admin"]["lead_contact"] == "@main"
    assert kw["status"] == "pending", (
        "ручка запуска принимает только pending/failed — иначе план не "
        "запустить вовсе")


def test_create_rejects_501_instead_of_silent_truncation():
    pool = _Pool()
    handler = _route(pool, "POST", "/api/miniapp/global_presence")
    response = asyncio.run(handler(_Request(_payload(501))))
    assert response.status == 400
    assert not pool.calls


def test_retry_requires_owner_plan_and_uses_saved_config():
    pool = _Pool()
    pool.plan = {"geo_selection": json.dumps({"virtual_admin": {
        "enabled": True, "topic": "Новости", "publish_mode": "review",
        "posts_per_day": 2, "lead_contact": "@main"}})}
    handler = _route(pool, "POST", "/api/miniapp/global_presence/{plan_id}/virtual_admin/retry")
    with patch("services.geo_va_link.retry_missing", new=AsyncMock(return_value={
        "checked": 2, "installed": 1, "failed": 1, "more": False})) as retry:
        response = asyncio.run(handler(_Request()))
    assert response.status == 200
    assert retry.await_args.args[:3] == (pool, OWNER, 93)
    assert retry.await_args.args[3]["lead_contact"] == "@main"
    assert any("owner_id=$2" in q and args == (93, OWNER) for q, args in pool.calls)


def test_detail_reports_actual_va_coverage():
    pool = _Pool()
    pool.plan = {"id": 93, "geo_selection": {"virtual_admin": {"enabled": True, "topic": "Новости"}}}
    handler = _route(pool, "GET", "/api/miniapp/global_presence/{plan_id}")
    response = asyncio.run(handler(_Request()))
    assert response.status == 200
    assert _data(response)["virtual_admin_coverage"] == {
        "eligible": 2, "installed": 1, "enabled": 1}
    assert _data(response)["ecosystem_destination"] == "204"
    assert _data(response)["ecosystem_unavailable"] is False


def test_keyword_order_preview_is_the_same_plan_the_worker_reads():
    handler = _route(_Pool(), "POST", "/api/miniapp/global_presence")
    payload = {**_payload(1), "name_pattern": "News {{CITY_NAME}}",
               "username_pattern": "news{{CITY_SLUG}}", "per_city": 2, "seo_permute": True}
    door = AsyncMock(return_value=(93, False))
    with patch("database.db.find_or_create_global_presence_plan", new=door):
        response = asyncio.run(handler(_Request(payload)))
    assert response.status == 200
    assert _data(response)["preview"] == [
        {"name": "News Town0", "username": "newstown0"},
        {"name": "Town0 News", "username": "town0news"},
    ]
    kw = door.await_args.kwargs
    assert kw["owner_id"] == OWNER
    assert kw["geo_selection"]["username_ordered"] is True
    assert [t["planned_username"] for t in kw["targets"]] == ["newstown0", "town0news"]


@pytest.mark.parametrize(("suffix", "primary", "choices"), [
    ("bot", "help_town0bot", ["town0_helpbot", "help_town01bot"]),
    ("_bot", "help_town0_bot", ["town0_help_bot", "help_town01_bot"]),
])
def test_geo_bot_shortlist_keeps_selected_suffix(suffix, primary, choices):
    handler = _route(_Pool(), "POST", "/api/miniapp/global_presence")
    payload = {**_payload(1), "asset_type": "bot", "virtual_admin": None,
               "name_pattern": "Help {{CITY_NAME}}", "bot_username_suffix": suffix,
               "username_pattern": "help_{{CITY_SLUG}}_bot", "seo_permute": True}
    door = AsyncMock(return_value=(93, False))
    with patch("database.db.find_or_create_global_presence_plan", new=door):
        response = asyncio.run(handler(_Request(payload)))
    assert response.status == 200
    assert _data(response)["preview"][0]["username"] == primary
    config = door.await_args.kwargs["geo_selection"]
    assert config["bot_username_suffix"] == suffix
    assert config["username_alternatives"][primary][:2] == choices


def _removing_one(address):
    return {address[:i] + address[i + 1:] for i, c in enumerate(address) if c.isalnum()}


@pytest.mark.parametrize(("asset_type", "suffix"), [
    ("channel", ""), ("group", ""), ("bot", "bot"), ("bot", "_bot"), ("full_package", ""),
])
def test_plan_for_many_cities_keeps_clean_orders_before_single_character(asset_type, suffix):
    # Production symptom: the same literal three keys for many cities. A
    # Telegram call is unnecessary to reproduce the collision in the preview.
    from itertools import permutations

    handler = _route(_Pool(), "POST", "/api/miniapp/global_presence")
    keys = ("news", "harbor", "weather")
    clean = {"_".join(parts) for parts in permutations(keys)}
    payload = {**_payload(240), "asset_type": asset_type, "virtual_admin": None,
               "name_pattern": "News {{CITY_NAME}}", "username_pattern": "_".join(keys),
               "seo_permute": True}
    if suffix:
        payload["bot_username_suffix"] = suffix
    door = AsyncMock(return_value=(93, False))
    with patch("database.db.find_or_create_global_presence_plan", new=door):
        response = asyncio.run(handler(_Request(payload)))
    assert response.status == 200
    kw = door.await_args.kwargs
    primaries = [t["planned_username"] for t in kw["targets"]]
    assert len(primaries) == len(set(primaries)) == 240
    assert _data(response)["preview"] == [
        {"name": t["planned_name"], "username": t["planned_username"]} for t in kw["targets"][:5]
    ]
    assert set(primaries[:6]) == {base + suffix for base in clean}
    alternatives = [u for items in kw["geo_selection"]["username_alternatives"].values() for u in items]
    assert len(set(primaries + alternatives)) == len(primaries + alternatives)
    for username in primaries[6:] + alternatives:
        assert username.endswith(suffix)
        base = username.removesuffix(suffix) if suffix else username
        assert _removing_one(base) & clean, username


def test_ordered_plan_exhaustion_rejects_before_writing_any_draft():
    handler = _route(_Pool(), "POST", "/api/miniapp/global_presence")
    payload = {**_payload(240), "username_pattern": "harbor", "seo_permute": True}
    door = AsyncMock(return_value=(93, False))
    with patch("database.db.find_or_create_global_presence_plan", new=door):
        response = asyncio.run(handler(_Request(payload)))
    assert response.status == 400
    assert "{{CITY_SLUG}}" in _data(response)["error"]
    door.assert_not_awaited()


def test_preferred_geography_in_a_later_row_is_not_used_by_a_duplicate():
    from services.presence_planner import build_targets

    rows = build_targets([{"city_slug": "harbor"}, {"city_slug": "harbor"}, {"city_slug": "town"}],
                         "channel", "News", "news_{{CITY_SLUG}}", [7], seo_permute=True)
    assert [row["planned_username"] for row in rows] == ["news_harbor", "harbor_news", "news_town"]


@pytest.mark.parametrize("account_ids", [[7, 8], [8], [True], ["9" * 60], []])
def test_geo_creation_does_not_save_a_reduced_or_invalid_roster(account_ids):
    handler = _route(_Pool(), "POST", "/api/miniapp/global_presence")
    draft = AsyncMock(return_value=(93, False))
    with patch("database.db.find_or_create_global_presence_plan", new=draft):
        response = asyncio.run(handler(_Request({**_payload(1), "account_ids": account_ids})))
    assert response.status == (409 if account_ids in ([7, 8], [8]) else 400)
    draft.assert_not_awaited()


def test_geo_creation_deduplicates_account_ids_and_uses_available_session_and_status():
    pool = _Pool()
    handler = _route(pool, "POST", "/api/miniapp/global_presence")
    draft = AsyncMock(return_value=(93, False))
    with patch("database.db.find_or_create_global_presence_plan", new=draft):
        response = asyncio.run(handler(_Request({**_payload(1), "account_ids": [7, "7"]})))
    assert response.status == 200
    assert draft.await_args.kwargs["account_selection"] == {"account_ids": [7]}
    sql, args = pool.calls[0]
    assert all(condition in sql for condition in ("a.owner_id=$1", "a.is_active=TRUE", "a.session_str IS NOT NULL"))
    assert args[:2] == (OWNER, [7]) and {"spamblock", "banned", "frozen"}.issubset(args[2])


def test_roster_lookup_failure_is_not_a_plan_without_accounts():
    pool = _Pool()
    pool.fetch = AsyncMock(side_effect=RuntimeError("no database"))
    handler = _route(pool, "POST", "/api/miniapp/global_presence")
    draft = AsyncMock(return_value=(93, False))
    with patch("database.db.find_or_create_global_presence_plan", new=draft):
        response = asyncio.run(handler(_Request(_payload(1))))
    assert response.status == 503
    draft.assert_not_awaited()
