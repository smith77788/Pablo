"""Шаблоны операций: сохранить удачную и запустить снова (ТЗ 27.05, раздел 05).

Тесты держат правила: запуск из шаблона идёт той же дверью шины и тем же
предпросмотром; на другие цели — только общим выбором и не шире шаблона
сверх потолка; типы со своей проверкой повтора в шаблон не попадают;
таблица заведена миграцией с контрольной суммой.
"""
from __future__ import annotations

import asyncio
import json
import pathlib

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_types_with_their_own_repeat_check_are_not_templated():
    from services import mini_app_op_templates as t
    from services import operation_bus as obus

    for op in ("deploy_network", "community_publish", *obus.CATALOG_PUBLICATION_TYPES):
        assert not t.can_template(op)
    assert not t.can_template("no_such_type")
    assert any(t.can_template(op) for op in obus.OP_REGISTRY)


def test_launch_from_template_has_the_shared_preview():
    from services import op_preview

    assert "/api/miniapp/op_template/{tpl_id}/launch" in op_preview.PREVIEW_ROUTES


def test_the_table_comes_with_a_locked_migration():
    assert (ROOT / "schema_v731_op_templates.sql").exists()
    assert "schema_v731_op_templates.sql" in (ROOT / "schema_checksums.txt").read_text()


def test_a_copy_does_not_carry_the_template_mark():
    from services import op_params_view as opv

    assert "from_template" in opv.CLONE_DROP


class Pool:
    def __init__(self, row):
        self.row, self.calls = row, []

    async def fetchrow(self, sql, *args):
        self.calls.append(sql)
        return self.row

    async def fetchval(self, sql, *args):
        return 1

    # Проверка владельца новых целей (target_sets.resolve): «свои» — все, кроме FOREIGN.
    async def fetch(self, sql, *args):
        return [{"id": i} for i in args[1] if i not in FOREIGN]


FOREIGN = {-999}


def _launch(monkeypatch, row, payload):
    pytest.importorskip("aiohttp.test_utils")
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from services import mini_app_api, mini_app_op_templates, operation_bus

    sent = []

    async def submit(pool, uid, op_type, params, *, total_items=0, label=None, **kw):
        sent.append((op_type, params, total_items, label))
        return 99

    monkeypatch.setattr(operation_bus, "submit", submit)
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda r: 7)
    app = web.Application()
    mini_app_op_templates.setup_routes(app, Pool(row))

    async def go():
        async with TestClient(TestServer(app)) as c:
            r = await c.post("/api/miniapp/op_template/5/launch", json=payload)
            return r.status, await r.json()

    return asyncio.new_event_loop().run_until_complete(go()), sent


def _row(ids):
    from services import operation_bus as obus

    op = next(o for o in obus.OP_REGISTRY if o not in obus.CATALOG_PUBLICATION_TYPES
              and o not in ("deploy_network", "community_publish"))
    return {"name": "RU", "op_type": op, "params": json.dumps({"channel_ids": ids}), "total_items": len(ids)}


def test_launch_on_other_targets_recounts_and_goes_through_the_bus(monkeypatch):
    (status, body), sent = _launch(monkeypatch, _row([-1, -2]), {"channel_ids": [-5, -6, -7]})
    assert status == 200 and body["new_id"] == 99
    op, params, total, label = sent[0]
    assert params["channel_ids"] == [-5, -6, -7] and total == 3 and label == "Шаблон «RU»"
    assert params["from_template"] == 5


def test_launch_does_not_grow_past_the_template_beyond_the_floor(monkeypatch):
    from services import op_params_view as opv

    many = list(range(-1, -(opv.RETARGET_GROWTH_FLOOR + 3), -1))
    (status, body), sent = _launch(monkeypatch, _row([-1]), {"channel_ids": many})
    assert status == 400 and "больше, чем в шаблоне" in body["error"] and not sent


def test_launch_refuses_other_peoples_or_malformed_targets(monkeypatch):
    """Разбор прода 02.01.2027 (#1324): сырой channel_ids шёл в params без
    проверки — чужие id, строка или словарь проходили проверку длины."""
    for bad in ([-5, -999], "-5,-6", {"a": 1}, [True]):
        (status, body), sent = _launch(monkeypatch, _row([-1, -2]), {"channel_ids": bad})
        assert status == 400 and not sent, bad
        assert body["error"]
