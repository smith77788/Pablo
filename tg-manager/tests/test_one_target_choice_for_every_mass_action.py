"""Один выбор целей на все массовые действия (ТЗ 27.05, разделы 05 и 19).

ТЗ: любое массовое действие работает на отмеченных объектах, на всей
экосистеме и на срезе по фильтру. До services/target_sets.py «весь срез»
умел только список аккаунтов для своих действий; остальные запуски брали
id из того, что экран успел загрузить. Тесты держат три вещи:

* срез аккаунтов в общем выборе — то же условие, что у списка аккаунтов;
* выбор не выходит за владельца: чужой id и чужая экосистема — ошибка;
* любой запуск, читающий account_ids или channel_ids, принимает общий
  выбор без правки обработчика, а старые списки id работают как раньше.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from services import target_sets as ts


class Pool:
    def __init__(self, fetch=None, fetchval=None):
        self.calls = []
        self._fetch = fetch or (lambda sql, args: [])
        self._fetchval = fetchval or (lambda sql, args: None)

    async def fetch(self, sql, *args):
        self.calls.append((sql, args))
        return self._fetch(sql, args)

    async def fetchval(self, sql, *args):
        self.calls.append((sql, args))
        return self._fetchval(sql, args)


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


@pytest.mark.parametrize("bad", [
    None, [], {"kind": "proxy", "ids": [1]}, {"kind": "account"},
    {"kind": "account", "ids": []}, {"kind": "account", "ids": [1], "ecosystem": 2},
    {"kind": "account", "ids": ["x"]}, {"kind": "account", "ids": [True]},
    {"kind": "account", "ecosystem": "2"}, {"kind": "account", "ecosystem": 0},
    {"kind": "account", "slice": "active"}, {"kind": "account", "owner_id": 5, "ids": [1]},
])
def test_a_malformed_choice_is_refused_in_plain_words(bad):
    with pytest.raises(ts.TargetSelectError) as e:
        ts.normalize(bad)
    assert str(e.value) and not str(e.value).isascii()


def test_marked_ids_must_all_belong_to_the_owner():
    pool = Pool(fetch=lambda sql, args: [{"id": 1}])
    with pytest.raises(ts.TargetSelectError, match="Не найдено у вас: 1 из 2"):
        run(ts.resolve(pool, 7, {"kind": "account", "ids": [1, 2]}))
    sql, args = pool.calls[0]
    assert "owner_id=$1" in sql and args[0] == 7


def test_someone_elses_ecosystem_is_not_a_target():
    pool = Pool(fetchval=lambda sql, args: None)
    with pytest.raises(ts.TargetSelectError, match="Экосистема не найдена"):
        run(ts.resolve(pool, 7, {"kind": "channel", "ecosystem": 3}))
    sql, args = pool.calls[0]
    assert "owner_id=$2" in sql and args == (3, 7)


def test_ecosystem_takes_its_channels_and_groups_from_the_one_membership_table():
    pool = Pool(fetchval=lambda sql, args: 1, fetch=lambda sql, args: [{"id": -100}, {"id": -200}])
    ids = run(ts.resolve(pool, 7, {"kind": "channel", "ecosystem": 3, "slice": {"type": "group"}}))
    assert ids == [-100, -200]
    sql, args = pool.calls[-1]
    assert "FROM managed_channels WHERE owner_id=$1" in sql
    assert "ecosystem_members" in sql and "ecosystem_channels" not in sql
    assert ["channel", "group"] in [a for a in args if isinstance(a, list)]
    assert "group" in args


def test_account_slice_is_the_same_condition_the_account_list_shows():
    from services import mini_app_accounts as acc

    pool = Pool(fetch=lambda sql, args: [{"id": 4}])
    run(ts.resolve(pool, 7, {"kind": "account", "slice": {"filter": "banned", "tag": "#RU"}}))
    sql, args = pool.calls[-1]
    where, wargs = acc._accounts_where(7, "banned", "", "", tag=acc._norm_tag("#RU"))
    assert where in sql and list(args[: len(wargs)]) == wargs
    # Список аккаунтов строит свой срез той же функцией, а не копией рядом.
    src = open(acc.__file__, encoding="utf-8").read()
    assert src.count("def _accounts_where(") == 1 and "\ndef _accounts_where(" in src


def test_unknown_slice_conditions_are_refused_not_ignored():
    with pytest.raises(ts.TargetSelectError, match="Неизвестное условие"):
        run(ts.resolve(Pool(), 7, {"kind": "account", "slice": {"filter": "all", "colour": "red"}}))
    with pytest.raises(ts.TargetSelectError, match="Неизвестный фильтр"):
        run(ts.resolve(Pool(), 7, {"kind": "account", "slice": {"filter": "everything"}}))


def test_a_choice_larger_than_the_cap_is_refused_instead_of_cut():
    pool = Pool(fetch=lambda sql, args: [{"id": i} for i in range(1, ts.CAP + 2)])
    with pytest.raises(ts.TargetSelectError, match="Сузьте срез"):
        run(ts.resolve(pool, 7, {"kind": "account", "slice": {"filter": "all"}}))


def test_old_clients_with_plain_id_lists_work_as_before():
    body = {"account_ids": [1, 2]}
    assert run(ts.ids_from_body(Pool(), 7, body, "account")) == [1, 2]
    assert run(ts.ids_from_body(Pool(), 7, {}, "account")) is None


def _app(pool, seen):
    from aiohttp import web
    from services import mini_app_targets

    async def launch(request):
        seen.append(await request.json())
        return web.json_response({"ok": True})

    def err(text, status):
        return web.json_response({"error": text}, status=status)

    app = web.Application(middlewares=[mini_app_targets.make_middleware(pool, err, lambda r: 7)])
    app.router.add_post("/api/miniapp/any_launch", launch)
    return app


def _post(app, payload):
    from aiohttp.test_utils import TestClient, TestServer

    async def go():
        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/api/miniapp/any_launch", json=payload)
            return resp.status, await resp.json()

    return run(go())


def test_any_launch_reading_account_ids_accepts_the_shared_choice():
    pytest.importorskip("aiohttp.test_utils")
    seen = []
    pool = Pool(fetchval=lambda sql, args: 1, fetch=lambda sql, args: [{"id": 11}, {"id": 12}])
    status, _ = _post(_app(pool, seen), {"account_select": {"ecosystem": 3}, "text": "hi"})
    assert status == 200
    assert seen == [{"text": "hi", "account_ids": [11, 12]}]


def test_choice_and_list_together_are_refused_before_the_launch_runs():
    pytest.importorskip("aiohttp.test_utils")
    seen = []
    status, body = _post(_app(Pool(), seen), {"account_select": {"ecosystem": 3}, "account_ids": [1]})
    assert status == 400 and "либо" in body["error"] and seen == []


def test_a_bad_choice_stops_the_launch_with_the_reason():
    pytest.importorskip("aiohttp.test_utils")
    seen = []
    status, body = _post(_app(Pool(fetchval=lambda s, a: None), seen), {"channel_select": {"ecosystem": 9}})
    assert status == 400 and body["error"] == "Экосистема не найдена" and seen == []


def test_an_empty_choice_never_reaches_a_launch_as_an_empty_list():
    # У части старых обработчиков пустой список значит «весь флот».
    pytest.importorskip("aiohttp.test_utils")
    seen = []
    pool = Pool(fetchval=lambda sql, args: 1, fetch=lambda sql, args: [])
    status, body = _post(_app(pool, seen), {"account_select": {"ecosystem": 3}})
    assert status == 400 and body["error"] == "В выборе нет ни одной цели" and seen == []


def test_launches_without_a_choice_pass_untouched():
    pytest.importorskip("aiohttp.test_utils")
    seen = []
    status, _ = _post(_app(Pool(), seen), {"account_ids": [5]})
    assert status == 200 and seen == [{"account_ids": [5]}]


def test_a_large_body_is_left_to_its_own_size_guard():
    # Большое тело не читается здесь: его встречает предохранитель размера
    # приложения с русским отказом (tests/test_miniapp_cloud_upload.py).
    import inspect
    from services import mini_app_targets

    src = inspect.getsource(mini_app_targets.make_middleware)
    assert src.index("MAX_SELECT_BODY") < src.index("await request.read()")
    assert mini_app_targets.MAX_SELECT_BODY <= 256 * 1024


def test_the_middleware_is_on_the_mini_app_and_the_count_route_exists():
    src = open("services/mini_app_api.py", encoding="utf-8").read()
    assert "_targets.make_middleware(pool, _err, _get_uid)" in src
    routes = open("tests/miniapp_routes_snapshot.txt", encoding="utf-8").read()
    assert "POST /api/miniapp/targets/resolve" in routes
