"""ДНК экосистемы работает в мини-аппе, а не только в боте.

РАЗРЫВ. Движок `ecosystem_brain` умеет снять с экосистемы слепок настроек
(ДНК), применить его к другой и клонировать экосистему вместе с составом. Все
три умения звал ТОЛЬКО `bot/handlers/ecosystems.py`: в мини-аппе экосистему
можно было создать, наполнить, переименовать и удалить — но не раскатать
настройки удачной на остальные, то есть ровно то, ради чего ДНК и заведена.
Владелец работает в мини-аппе, значит умения для него почти не существовало.

Проверяется цепочка целиком: ручка → движок → база, плюс что подписи
изменённых полей приходят по-русски С СЕРВЕРА (экран, печатающий
`ecosystem_type`, владельцу бесполезен) и что чужой слепок и чужая экосистема
отбиваются 404, а не отдаются.

ПОЧЕМУ ЖИВАЯ БАЗА. Слепок лежит в `ecosystem_dna.template_data` (jsonb), и
asyncpg отдаёт jsonb СТРОКОЙ — на заглушке пула применение «проходило» бы с
пустыми изменениями, а в базе либо меняло настройки, либо нет.

КАК ЗАПУСТИТЬ — см. докстринг tests/test_invite_e2e_postgres.py; переменная
та же, INFRAGRAM_TEST_DSN.
"""
from __future__ import annotations

import asyncio
import glob
import json as _json
import os
import re

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OWNER = 991882
STRANGER = 991883
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


@pytest.fixture(scope="module")
def pool():
    import asyncpg

    async def _mk():
        p = await asyncpg.create_pool(DSN, min_size=1, max_size=4)
        files = ["schema.sql"] + sorted(
            glob.glob(os.path.join(ROOT, "schema_v*.sql")),
            key=lambda f: int(re.search(r"schema_v(\d+)", f).group(1)))
        for f in files:
            path = f if os.path.isabs(f) else os.path.join(ROOT, f)
            if not os.path.exists(path):
                continue
            try:
                await p.execute(open(path, encoding="utf-8").read())
            except Exception:
                pass
        return p

    try:
        p = _run(_mk())
    except Exception as exc:
        pytest.skip(f"Postgres по INFRAGRAM_TEST_DSN недоступен: {str(exc)[:120]}")
    _run(_wipe(p))
    yield p
    _run(_wipe(p))
    _run(p.close())


async def _wipe(p):
    for owner in (OWNER, STRANGER):
        for sql in ("DELETE FROM ecosystem_dna WHERE owner_id=$1",
                    "DELETE FROM ecosystem_members WHERE ecosystem_id IN"
                    " (SELECT id FROM ecosystems WHERE owner_id=$1)",
                    "DELETE FROM ecosystems WHERE owner_id=$1"):
            try:
                await p.execute(sql, owner)
            except Exception:
                pass


def _call(path: str, query=None, body=None, match=None, pool=None,
          method: str = "GET", uid: int = OWNER):
    from unittest.mock import patch
    from aiohttp import web
    from multidict import CIMultiDict, MultiDict
    from yarl import URL
    from services import mini_app_networks

    query = query or {}

    class _Req:
        def __init__(self):
            self.method = method
            self.path = path
            self.match_info = dict(match or {})
            self.headers = CIMultiDict({"Authorization": "Bearer t"})
            self.query = MultiDict(query)
            self.query_string = URL(path).with_query(query).query_string
            self.can_read_body = body is not None
            self.rel_url = URL(path).with_query(query)
            self.url = URL("https://test.local" + path).with_query(query)
            self.cookies = {}
            self.scheme = "https"
            self.host = "test.local"

        async def json(self):
            if body is None:
                raise ValueError("нет тела")
            return body

    with patch("services.mini_app_api._get_uid", return_value=uid):
        app = web.Application()
        mini_app_networks.setup_routes(app, pool)
        handler = None
        for route in app.router.routes():
            info = route.resource.get_info() if route.resource else {}
            fmt = info.get("path") or info.get("formatter") or ""
            if route.method != method or not fmt:
                continue
            if fmt == path or re.fullmatch(re.sub(r"\{[^}]+\}", "[^/]+", fmt), path):
                handler = route.handler
                break
        assert handler, f"ручка {method} {path} не зарегистрирована"
        resp = _run(handler(_Req()))
    return resp.status, _json.loads(resp.text)


def _eco(pool, owner: int, name: str, eco_type: str = "regional",
         region: str = "") -> int:
    return _run(pool.fetchval(
        """INSERT INTO ecosystems(owner_id, name, ecosystem_type, region, description)
           VALUES($1,$2,$3,$4,'') RETURNING id""", owner, name, eco_type, region))


def test_capture_then_apply_moves_the_settings(pool):
    source = _eco(pool, OWNER, "Москва — образец", "regional", "msk")
    target = _eco(pool, OWNER, "Казань", "custom", "")

    st, d = _call(f"/api/miniapp/ecosystem/{source}/dna/capture",
                  body={"name": "Образец региона", "dna_type": "regional"},
                  match={"eco_id": str(source)}, pool=pool, method="POST")
    assert st == 200 and d.get("dna_id"), f"слепок не снялся: {st} {d}"
    dna_id = int(d["dna_id"])

    st, lst = _call("/api/miniapp/ecosystem_dna", query={"limit": "10"}, pool=pool)
    assert st == 200, lst
    names = {r["name"] for r in lst["items"]}
    assert "Образец региона" in names, f"слепка нет в списке: {names}"
    assert int(lst["total"]) >= 1 and "page" in lst, (
        "список слепков не говорит, сколько их всего")
    mine = [r for r in lst["items"] if r["name"] == "Образец региона"][0]
    assert mine["mine"] is True, "свой слепок помечен чужим — кнопку удаления скроют"
    assert mine["type_ru"] and mine["type_ru"] != mine["dna_type"], (
        f"тип слепка уходит на экран английским: {mine}")

    st, applied = _call(f"/api/miniapp/ecosystem/{target}/dna/apply",
                        body={"dna_id": dna_id}, match={"eco_id": str(target)},
                        pool=pool, method="POST")
    assert st == 200, applied
    labels = {c["label"] for c in applied["changed"]}
    assert labels, f"применение ничего не изменило: {applied}"
    assert all(c["label"] != c["field"] for c in applied["changed"]), (
        f"подписи полей — имена столбцов: {applied['changed']}")
    assert not any(c["field"] == "dna_id" for c in applied["changed"]), (
        "служебный dna_id показан владельцу как изменённое поле")

    row = _run(pool.fetchrow(
        "SELECT ecosystem_type, region FROM ecosystems WHERE id=$1", target))
    assert row["ecosystem_type"] == "regional", (
        f"настройки до базы не доехали: {dict(row)}")
    assert (row["region"] or "") == "msk", f"регион не перенёсся: {dict(row)}"


def test_a_clone_takes_the_members_along(pool):
    source = _eco(pool, OWNER, "Сеть-образец", "publishing", "spb")
    for otype, oid in (("channel", 4242), ("bot", 77)):
        _run(pool.execute(
            """INSERT INTO ecosystem_members(ecosystem_id, owner_id, object_type,
                                            object_id, role)
               VALUES($1,$2,$3,$4,'member')""", source, OWNER, otype, oid))

    st, d = _call(f"/api/miniapp/ecosystem/{source}/clone",
                  body={"name": "Сеть-копия"}, match={"eco_id": str(source)},
                  pool=pool, method="POST")
    assert st == 200 and d.get("eco_id"), f"копия не создалась: {st} {d}"
    new_id = int(d["eco_id"])
    assert new_id != source, "вернулась та же экосистема"
    members = _run(pool.fetch(
        "SELECT object_type, object_id FROM ecosystem_members WHERE ecosystem_id=$1",
        new_id))
    assert {(m["object_type"], m["object_id"]) for m in members} == {
        ("channel", 4242), ("bot", 77)}, (
        f"копия без состава — тогда это просто новая пустая экосистема: {members}")


def test_a_foreign_ecosystem_is_not_captured(pool):
    foreign = _eco(pool, STRANGER, "Чужая", "regional", "kzn")
    st, d = _call(f"/api/miniapp/ecosystem/{foreign}/dna/capture",
                  body={"name": "Своя копия чужого"},
                  match={"eco_id": str(foreign)}, pool=pool, method="POST")
    assert st == 404, f"снят слепок с чужой экосистемы: {st} {d}"
    st, d = _call(f"/api/miniapp/ecosystem/{foreign}/clone",
                  body={"name": "Чужая копия"}, match={"eco_id": str(foreign)},
                  pool=pool, method="POST")
    assert st == 404, f"склонирована чужая экосистема: {st} {d}"


def test_a_foreign_dna_is_not_applied_and_not_deleted(pool):
    mine = _eco(pool, OWNER, "Моя", "custom", "")
    foreign_dna = _run(pool.fetchval(
        """INSERT INTO ecosystem_dna(owner_id, name, dna_type, template_data)
           VALUES($1,'Чужой слепок','regional','{"region":"nsk"}'::jsonb)
           RETURNING id""", STRANGER))
    st, d = _call(f"/api/miniapp/ecosystem/{mine}/dna/apply",
                  body={"dna_id": int(foreign_dna)}, match={"eco_id": str(mine)},
                  pool=pool, method="POST")
    assert st == 404, f"применён чужой слепок: {st} {d}"
    st, d = _call(f"/api/miniapp/ecosystem_dna/{int(foreign_dna)}",
                  match={"dna_id": str(foreign_dna)}, pool=pool, method="DELETE")
    assert st == 404, f"удалён чужой слепок: {st} {d}"
    assert _run(pool.fetchval(
        "SELECT COUNT(*) FROM ecosystem_dna WHERE id=$1", int(foreign_dna))) == 1, (
        "чужой слепок всё-таки удалён")


def test_a_nameless_capture_is_refused(pool):
    eco = _eco(pool, OWNER, "Без имени", "custom", "")
    st, d = _call(f"/api/miniapp/ecosystem/{eco}/dna/capture", body={"name": "  "},
                  match={"eco_id": str(eco)}, pool=pool, method="POST")
    assert st == 400 and "азовите" in str(d), (
        f"безымянный слепок принят — в списке его не выбрать: {st} {d}")
