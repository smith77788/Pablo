"""Парсер материалов на живой базе, через настоящие маршруты мини-аппа.

Доказываем: изоляцию владельцев по каждой ручке, пересчёт только затронутого,
сохранность прежних состояний, продолжение после обрыва, отзыв разрешения без
остатков и проверяемость каждого показанного значения.
"""
from __future__ import annotations

import asyncio
import io
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
A, B = 993591, 993592
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

HEAD = "Артикул;Название;Цена, руб;Количество;Сумма, руб\n"
ROWS = [("А-1", "Стол дубовый", 12500, 2), ("А-2", "Стул белый", 3200, 4), ("А-3", "Лампа", 1990, 7), ("А-4", "Шкаф", 45000, 3),
        ("А-5", "Полка", 1250, 10), ("А-6", "Тумба", 7100, 2), ("А-7", "Кресло", 9900, 3), ("А-8", "Диван", 55300, 5)]
GOAL = "артикул, название, цена, количество, сумма"


def _csv(rows=ROWS, head=HEAD):
    return head + "".join(f"{a};{n};{p};{q};{p * q}\n" for a, n, p, q in rows)


def _run(body):
    async def go():
        import asyncpg
        from aiohttp import FormData, web
        from aiohttp.test_utils import TestClient, TestServer

        from services import mini_app_api, mini_app_doclab
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=6)
        who = {"uid": A}
        old, mini_app_api._get_uid = mini_app_api._get_uid, lambda request: who["uid"]
        app = web.Application()
        mini_app_doclab.setup_routes(app, pool)
        client = TestClient(TestServer(app))

        async def clean():
            await pool.execute("DELETE FROM dl_projects WHERE owner_id = ANY($1::bigint[])", [A, B])

        async def call(method, path="", data=None, status=200, uid=A, file=None, raw=False):
            who["uid"] = uid
            kw = {"json": data} if data is not None else {}
            if file:
                f = FormData()
                f.add_field("file", io.BytesIO(file[1]), filename=file[0])
                for k, v in (data or {}).items():
                    f.add_field(k, str(v))
                kw = {"data": f}
            r = await client.request(method, "/api/miniapp/doclab" + path, **kw)
            if raw:
                assert r.status == status
                return await r.read()
            d = await r.json()
            assert r.status == status, (method, path, r.status, d)
            return d

        try:
            await clean()
            await client.start_server()
            await body(call, pool)
            await clean()
        finally:
            mini_app_api._get_uid = old
            await client.close()
            await pool.close()
    asyncio.run(go())


async def _project(call, text=None, goal=GOAL):
    pid = (await call("POST", "", {"goal": goal, "text": text or _csv(), "name": "Прайс", "origin": "own"}))["id"]
    await call("POST", f"/{pid}/start", {})
    return pid


def test_nothing_is_extracted_before_the_owner_confirms_and_every_value_has_a_proof():
    async def body(call, pool):
        pid = (await call("POST", "", {"goal": GOAL, "origin": "own"}, file=("прайс.csv", _csv().encode())))["id"]
        st = await call("GET", f"/{pid}")
        assert st["status"] == "draft" and st["total"] == 0 and all(f["why"] for f in st["fields"])
        assert await pool.fetchval("SELECT COUNT(*) FROM dl_rows r JOIN dl_versions v ON v.id=r.version_id JOIN dl_materials m ON m.id=v.material_id "
                                   "WHERE m.project_id=$1", pid) == 0
        await call("POST", f"/{pid}/start", {})
        st = await call("GET", f"/{pid}")
        assert st["total"] == len(ROWS) and st["links"] and not st["materials"][0]["result"]["questions"]
        recs = await call("GET", f"/{pid}/records")
        assert recs["total"] == len(ROWS)
        n = 0
        for it in recs["items"]:
            rec = await call("POST", f"/{pid}/record", {"key": it["key"]})
            for f in st["fields"]:
                s = rec["sources"][0]
                p = await call("POST", f"/{pid}/proof", {"version": s["version"], "i": s["i"], "field": f["id"]})
                assert p["checked"] == "" and p["value"] == it["fields"][f["id"]]["text"] and p["fragment"]["rows"]
                n += 1
        assert n == len(ROWS) * 5
    _run(body)


def test_owners_are_isolated_on_every_route():
    async def body(call, pool):
        pid = await _project(call)
        st = await call("GET", f"/{pid}")
        m, v = st["materials"][0]["id"], st["materials"][0]["versions"][0]["id"]
        before = await pool.fetchval("SELECT md5(string_agg(t::text, '')) FROM dl_projects t WHERE id=$1", pid)
        for method, path, data in [
            ("GET", "", None), ("DELETE", "", None), ("POST", "/start", {}), ("POST", "/compile", {"goal": "цена"}), ("GET", "/schema", None),
            ("POST", "/schema", {"base": st["schema_id"], "schema": {"fields": [{"title": "x", "type": "text"}]}, "chain": [{"type": "source"}, {"type": "extract"}]}),
            ("POST", "/schema", {"base": st["schema_id"], "restore": st["schema_id"]}),
            ("GET", "/history", None), ("POST", "/material", {"text": "a;b\n1;2\n3;4", "origin": "own"}), ("POST", "/answer", {"material": m, "field": "цена", "kind": "reset"}),
            ("POST", "/revoke", {"material": m}), ("GET", "/records", None), ("POST", "/record", {"key": "а-1"}),
            ("POST", "/proof", {"version": v, "i": 0, "field": "цена"}), ("POST", "/twin", {}), ("GET", "/export", None)]:
            await call(method, f"/{pid}{path}", data, status=404, uid=B)
        assert (await call("GET", "", uid=B))["projects"] == []
        assert before == await pool.fetchval("SELECT md5(string_agg(t::text, '')) FROM dl_projects t WHERE id=$1", pid)
        # Свой проект не открывает чужую версию материала.
        other = (await call("POST", "", {"goal": GOAL, "text": _csv(), "origin": "own"}, uid=B))["id"]
        await call("POST", f"/{other}/proof", {"version": v, "i": 0, "field": "цена"}, status=404, uid=B)
        await call("POST", f"/{other}/material", {"text": _csv(ROWS[:5]), "material": m, "origin": "own"}, status=404, uid=B)
        await call("POST", f"/{other}/revoke", {"material": m}, status=404, uid=B)
    _run(body)


def test_a_new_version_rebuilds_only_what_changed_and_keeps_the_past():
    async def body(call, pool):
        pid = await _project(call)
        m = (await call("GET", f"/{pid}"))["materials"][0]["id"]
        stamp = {r["key"]: r["changed_at"] for r in await pool.fetch("SELECT key, changed_at FROM dl_entities WHERE project_id=$1", pid)}
        # Новая строка в начале сдвигает все адреса, но меняет только одну цену и добавляет одну запись.
        rows = [("А-9", "Комод", 8800, 2), *[(a, n, 3500 if a == "А-2" else p, q) for a, n, p, q in ROWS]]
        d = await call("POST", f"/{pid}/material", {"text": _csv(rows), "material": m})
        assert d["done"]["entities"] == 2, d
        now = {r["key"]: r["changed_at"] for r in await pool.fetch("SELECT key, changed_at FROM dl_entities WHERE project_id=$1", pid)}
        assert {k for k in now if now[k] != stamp.get(k)} == {"а-2", "а-9"}
        rec = await call("POST", f"/{pid}/record", {"key": "а-2"})
        assert rec["fields"]["цена"]["kind"] == "version" and "3\u00a0200" in rec["fields"]["цена"]["why"]
        assert rec["past"][0]["fields"]["цена"]["text"].startswith("3\u00a0200")
        # Доказательство неизменной записи указывает на новую строку новой версии и сходится.
        rec = await call("POST", f"/{pid}/record", {"key": "а-1"})
        s = rec["sources"][0]
        p = await call("POST", f"/{pid}/proof", {"version": s["version"], "i": s["i"], "field": "цена"})
        assert p["checked"] == "" and p["material"]["n"] == 2 and p["proof"]["at"][1] == 2
        # Старая версия по-прежнему открывается.
        old = next(x for x in (await call("POST", f"/{pid}/record", {"key": "а-2"}))["sources"] if x["old"])
        p = await call("POST", f"/{pid}/proof", {"version": old["version"], "i": old["i"], "field": "цена"})
        assert p["checked"] == "" and p["value"].startswith("3\u00a0200")
        # Запись, пропавшая из источника, уходит из результата, но остаётся в истории.
        d = await call("POST", f"/{pid}/material", {"text": _csv(rows[:-1]), "material": m})
        assert d["done"]["dropped"] == 1
        assert await pool.fetchval("SELECT COUNT(*) FROM dl_entity_log WHERE project_id=$1 AND key='а-8'", pid) == 1
        await call("POST", f"/{pid}/material", {"text": _csv(rows[:-1]), "material": m}, status=400)
        assert (await call("POST", f"/{pid}/start", {}))["done"] == {"materials": 0, "entities": 0, "dropped": 0}, "повтор ничего не пересчитывает"
    _run(body)


def test_sources_disagree_and_nothing_is_chosen_silently():
    async def body(call, pool):
        pid = await _project(call)
        two = "Code\tItem\tPrice\tQty\nА-1\tСтол дубовый\t12 900\t2\nА-2\tСтул белый\tуточняется\t4\nА-3\tЛампа\t1 990\t7\nА-4\tШкаф\t45 000\t3\nА-5\tПолка\t1 250\t10\n"
        mid = (await call("POST", f"/{pid}/material", {"text": two, "name": "Поставщик", "origin": "given"}))["material"]
        st = await call("GET", f"/{pid}")
        for q in next(m for m in st["materials"] if m["id"] == mid)["result"]["questions"]:
            assert q["kind"] in ("column", "absent"), q
        kinds = {k: (await call("POST", f"/{pid}/record", {"key": k}))["fields"]["цена"] for k in ("а-1", "а-2", "а-3")}
        assert kinds["а-1"]["kind"] in ("conflict", "misread") and "v" not in kinds["а-1"] or kinds["а-1"]["kind"] == "misread", kinds["а-1"]
        assert kinds["а-2"]["kind"] == "unknown" and kinds["а-2"]["v"] == "3200"
        assert (await call("GET", f"/{pid}/records?open=1"))["total"] >= 1
        table = (await call("GET", f"/{pid}/export?format=csv", raw=True)).decode("utf-8-sig")
        assert "12900" not in table and "12500 RUB" not in table.split("А-1")[1].split("\n")[0], "спорное значение ушло в файл"
        full = json.loads(await call("GET", f"/{pid}/export?format=json", raw=True))
        assert len(full["rows"]) == len(ROWS) + 5 and all(len(x["layer"]) == 64 for r in full["rows"] for x in r["values"].values())
    _run(body)


def test_an_answer_is_remembered_for_its_source_only():
    async def body(call, pool):
        def tab(sep, k):
            return "Название;Дата\n" + "".join(f"Дело {i};{i:02d}{sep}{i + k:02d}{sep}2026\n" for i in range(1, 7))
        pid = await _project(call, tab("/", 3), "название, дата")
        q = (await call("GET", f"/{pid}"))["materials"][0]
        assert [x["kind"] for x in q["result"]["questions"]] == ["reading"] and q["result"]["stats"]["дата"]["ambiguous"] == 6
        await call("POST", f"/{pid}/answer", {"material": q["id"], "field": "дата", "kind": "reading", "value": "point"}, status=400)
        await call("POST", f"/{pid}/answer", {"material": q["id"], "field": "дата", "kind": "reading", "value": "mdy"})
        st = (await call("GET", f"/{pid}"))["materials"][0]
        assert not st["result"]["questions"] and st["result"]["stats"]["дата"]["ok"] == 6
        await call("POST", f"/{pid}/material", {"text": tab("/", 4), "material": q["id"]})
        assert not (await call("GET", f"/{pid}"))["materials"][0]["result"]["questions"], "новая версия того же источника уже понятна"
        await call("POST", f"/{pid}/material", {"text": tab("/", 5), "origin": "public"})
        assert (await call("GET", f"/{pid}"))["materials"][1]["result"]["questions"], "чужому источнику ответ не подходит"
    _run(body)


def test_interrupted_work_continues_where_it_stopped(monkeypatch):
    async def body(call, pool):
        from services.doclab import store
        pid = await _project(call)
        good = store._entities

        async def dies(*a):
            raise RuntimeError("процесс убит")
        monkeypatch.setattr(store, "_entities", dies)
        await call("POST", f"/{pid}/material", {"text": _csv(ROWS[2:]), "origin": "own", "name": "Второй"}, status=500)
        assert await pool.fetchval("SELECT COUNT(*) FROM dl_entities WHERE project_id=$1 AND cardinality(materials)=2", pid) == 0
        monkeypatch.setattr(store, "_entities", good)
        work, calls = store._work, []
        monkeypatch.setattr(store, "_work", lambda *a: calls.append(1) or work(*a))
        st = await call("GET", f"/{pid}")
        assert calls == [], "материал уже посчитан — второй раз не считаем"
        assert st["total"] == len(ROWS)
        assert await pool.fetchval("SELECT COUNT(*) FROM dl_entities WHERE project_id=$1 AND cardinality(materials)=2", pid) == len(ROWS) - 2
        a = await pool.fetch("SELECT key, dep, body FROM dl_entities WHERE project_id=$1 ORDER BY key", pid)
        await pool.execute("DELETE FROM dl_entities WHERE project_id=$1", pid)
        await call("GET", f"/{pid}")
        assert a == await pool.fetch("SELECT key, dep, body FROM dl_entities WHERE project_id=$1 ORDER BY key", pid), "с нуля получается то же самое"
    _run(body)


def test_two_requests_at_once_do_not_break_the_result():
    async def body(call, pool):
        from services.doclab import store
        pid = await _project(call)
        await asyncio.gather(*(store.add_material(pool, A, pid, f"М{i}", _csv([(a, n, p + i, q) for a, n, p, q in ROWS]).encode(), "own") for i in range(1, 5)))
        await asyncio.gather(*(store.settle(pool, A, pid) for _ in range(4)))
        st = await call("GET", f"/{pid}")
        assert st["total"] == len(ROWS) and all(m["ready"] for m in st["materials"])
        assert await pool.fetchval("SELECT MIN(cardinality(materials)) FROM dl_entities WHERE project_id=$1", pid) == 5
    _run(body)


def test_revoked_permission_leaves_no_trace_of_the_material():
    async def body(call, pool):
        pid = await _project(call)
        secret = _csv([("С-77", "Секретный шкаф", 77123, 3), *ROWS[:5]])
        mid = (await call("POST", f"/{pid}/material", {"text": secret, "origin": "given", "name": "Чужой"}))["material"]
        await call("POST", f"/{pid}/material", {"text": secret.replace("77123", "77321").replace("231369", "231963"), "material": mid})
        assert (await call("POST", f"/{pid}/record", {"key": "с-77"}))["past"]
        await call("POST", f"/{pid}/revoke", {"material": mid})
        for t in ("dl_versions", "dl_rows", "dl_results", "dl_entities", "dl_entity_log", "dl_schemas"):
            left = await pool.fetchval(f"SELECT COUNT(*) FROM {t} t WHERE lower(t::text) LIKE '%77123%' OR lower(t::text) LIKE '%77321%' OR lower(t::text) LIKE '%секретный%'")
            assert left == 0, t
        st = await call("GET", f"/{pid}")
        assert st["total"] == len(ROWS) and [m["revoked"] for m in st["materials"]] == [False, True]
        assert (await call("POST", f"/{pid}/record", {"key": "а-1"}))["fields"]["цена"]["v"] == "12500"
        await call("POST", f"/{pid}/revoke", {"material": mid}, status=404)
    _run(body)


def test_schema_versions_conflicts_and_blocks():
    async def body(call, pool):
        pid = await _project(call)
        s = await call("GET", f"/{pid}/schema")
        chain = s["chain"]
        chain.insert(2, {"type": "normalize", "field": "название", "how": "upper"})
        next(b for b in chain if b["type"] == "check")["rules"] = [{"field": "цена", "rule": ">", "value": "3000"}]
        new = (await call("POST", f"/{pid}/schema", {"base": s["schema_id"], "schema": s["schema"], "chain": chain, "reason": "Правка"}))["schema_id"]
        await call("POST", f"/{pid}/schema", {"base": s["schema_id"], "schema": s["schema"], "chain": s["chain"][:3]}, status=409)
        rec = await call("POST", f"/{pid}/record", {"key": "а-1"})
        assert rec["fields"]["название"]["text"] == "СТОЛ ДУБОВЫЙ"
        src = rec["sources"][0]
        p = await call("POST", f"/{pid}/proof", {"version": src["version"], "i": src["i"], "field": "название"})
        assert p["checked"] == "" and p["value"] == "Стол дубовый" and "заглавными" in p["steps_text"][0]
        rep = (await call("GET", f"/{pid}"))["materials"][0]["result"]["blocks"]
        assert [b["type"] for b in rep] == ["normalize", "check"] and rep[1]["bad"] == 2
        for bad in ([{"type": "extract"}, {"type": "source"}], [{"type": "source"}, {"type": "check"}], [*chain, {"type": "check", "rules": []}],
                    [{"type": "source"}, {"type": "extract"}, {"type": "normalize", "field": "цена", "how": "upper"}]):
            await call("POST", f"/{pid}/schema", {"base": new, "schema": s["schema"], "chain": bad}, status=400)
        await call("POST", f"/{pid}/schema", {"base": new, "restore": s["schema_id"]})
        assert (await call("POST", f"/{pid}/record", {"key": "а-1"}))["fields"]["название"]["text"] == "Стол дубовый"
        assert len((await call("GET", f"/{pid}/history"))["versions"]) == 3
    _run(body)


def test_personal_data_stays_out_of_files_until_allowed():
    async def body(call, pool):
        text = "Имя;Телефон;Город\n" + "".join(f"Человек {i};+7900123456{i};Омск\n" for i in range(7))
        pid = await _project(call, text, "имя, телефон, город")
        assert (await call("GET", f"/{pid}"))["personal"] == ["телефон"]
        for fmt in ("csv", "json"):
            assert b"7900123456" not in await call("GET", f"/{pid}/export?format={fmt}", raw=True)
        s = await call("GET", f"/{pid}/schema")
        s["chain"][-1]["personal"] = True
        await call("POST", f"/{pid}/schema", {"base": s["schema_id"], "schema": s["schema"], "chain": s["chain"]})
        assert b"79001234560" in await call("GET", f"/{pid}/export?format=csv", raw=True)
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(await call("GET", f"/{pid}/export", raw=True)))
        assert wb.active.max_row == 8
    _run(body)


def test_bad_input_is_refused_in_words():
    async def body(call, pool):
        for d in ({}, {"text": "a;b\n1;2", "goal": ""}, {"text": "a;b\n1;2\n3;4", "origin": "stolen"}, {"text": "просто", "origin": "own", "goal": "вес брутто"}):
            r = await call("POST", "", d, status=400)
            assert r["error"] and not r["error"].isascii()
        await call("POST", "", {"goal": "", "origin": "own"}, file=("a.xlsx", b"PK\x03\x04broken"), status=400)
        pid = await _project(call)
        for path in ("/records?offset=-1", "/records?limit=x"):
            await call("GET", f"/{pid}{path}", status=400)
        await call("GET", "/99999999999999999999", status=404)
        await call("GET", f"/{pid}/records?q=%25_%00", status=200)
        assert (await call("POST", f"/{pid}/twin", {}))["safe"] >= 90
    _run(body)


def test_one_strange_material_does_not_lock_the_project(monkeypatch, caplog):
    """Необъяснимый сбой на одном материале виден у него, а остальные результаты открываются."""
    from services.doclab import engine as en

    async def body(call, pool):
        pid = (await call("POST", "", {"goal": GOAL, "origin": "own"}, file=("a.csv", _csv().encode())))["id"]
        await call("POST", f"/{pid}/start", {})
        real = en.run

        def boom(schema, layer, answers=None, **kw):
            if any("Бомба" in c for g in layer["grids"] for r in g["rows"] for c in r):
                raise ZeroDivisionError("synthetic-private-doc-marker-42")
            return real(schema, layer, answers, **kw)
        monkeypatch.setattr(en, "run", boom)
        await call("POST", f"/{pid}/material", {"origin": "own"}, file=("b.csv", _csv([("А-9", "Бомба", 5, 1), *ROWS]).encode()))
        d = await call("GET", f"/{pid}")
        assert ["не удалось" in m["error"] for m in d["materials"]] == [False, True]
        assert (await call("GET", f"/{pid}/records"))["total"] == 8
    _run(body)
    assert "doclab" in caplog.text
    assert "synthetic-private-doc-marker-42" not in caplog.text


def test_search_looks_at_values_the_way_people_write_them():
    async def body(call, pool):
        pid = (await call("POST", "", {"goal": GOAL, "origin": "own"}, file=("a.csv", _csv().encode())))["id"]
        await call("POST", f"/{pid}/start", {})
        for q, n in (("12 500", 2), ("12500", 2), ("3 200", 1), ("ШКАФ", 1), ("kind", 0), ("%", 0), ("_", 0), ("", 8)):
            r = await call("GET", f"/{pid}/records?q=" + q.replace("%", "%25").replace(" ", "%20"))
            assert r["total"] == n, q
        # Без блока «Сравнение» показываются строки: те же поиск, отбор и страницы.
        sc = await call("GET", f"/{pid}/schema")
        await call("POST", f"/{pid}/schema", {"base": sc["schema_id"], "schema": sc["schema"], "chain": [b for b in sc["chain"] if b["type"] != "compare"]})
        a, b = [await call("GET", f"/{pid}/records?limit=5&offset={o}") for o in (0, 5)]
        assert a["mode"] == "rows" and a["total"] == 8 and [x["i"] for x in a["items"] + b["items"]] == list(range(8))
        assert (await call("GET", f"/{pid}/records?q=3%20200"))["total"] == 1
        assert (await call("GET", f"/{pid}/records?open=1"))["total"] == 0
    _run(body)


def test_limits_count_living_rows_and_owner_bytes(monkeypatch):
    from services.doclab import store

    async def body(call, pool):
        monkeypatch.setattr(store, "MAX_PROJECT_ROWS", 20)
        pid = (await call("POST", "", {"goal": GOAL, "origin": "own"}, file=("a.csv", _csv().encode())))["id"]
        await call("POST", f"/{pid}/start", {})
        mid = (await call("GET", f"/{pid}"))["materials"][0]["id"]
        for p in range(1, 5):                  # новые версии места не добавляют
            await call("POST", f"/{pid}/material", {"material": mid}, file=("a.csv", _csv([("А-1", "Стол дубовый", 12500 + p, 2), *ROWS[1:]]).encode()))
        assert await pool.fetchval("SELECT COUNT(DISTINCT r.version_id) FROM dl_rows r JOIN dl_versions v ON v.id=r.version_id WHERE v.material_id=$1", mid) == 2
        await call("POST", f"/{pid}/material", {"origin": "own"}, file=("b.csv", _csv().encode()))
        d = await call("POST", f"/{pid}/material", {"origin": "own"}, status=400, file=("c.csv", _csv().encode()))
        assert "больше 20 строк" in d["error"]
        monkeypatch.setattr(store, "MAX_OWNER_BYTES", 1000)
        d = await call("POST", "", {"goal": GOAL, "origin": "own"}, status=400, file=("a.csv", _csv().encode()))
        assert "МБ" in d["error"]
        monkeypatch.setattr(store, "MAX_OWNER_BYTES", 5000)      # чужие материалы в счёт не идут
        await call("POST", "", {"goal": GOAL, "origin": "own"}, uid=B, file=("a.csv", _csv().encode()))
    _run(body)


def test_a_malformed_schema_is_a_refusal_not_a_failure():
    async def body(call, pool):
        pid = (await call("POST", "", {"goal": GOAL, "origin": "own"}, file=("a.csv", _csv().encode())))["id"]
        sc = await call("GET", f"/{pid}/schema")
        f = sc["schema"]["fields"][0]
        for schema, chain in ((None, None), ({"fields": [1]}, []), ({"fields": [{**f, "hints": 5}]}, sc["chain"]),
                              ({**sc["schema"], "links": [{"op": [], "a": {}, "b": 1, "c": 2}]}, sc["chain"]),
                              (sc["schema"], [{"type": []}, {}]), (sc["schema"], [{"type": "source"}, {"type": "extract"}, {"type": "check", "rules": {"a": 1}}]),
                              (sc["schema"], [{"type": "source"}, {"type": "extract"}, {"type": "check", "rules": [{"field": [], "rule": "<"}]}])):
            d = await call("POST", f"/{pid}/schema", {"base": sc["schema_id"], "schema": schema, "chain": chain}, status=400)
            assert d["error"]
        await call("POST", f"/{pid}/proof", {"version": 10 ** 11, "i": 10 ** 11, "field": "цена"}, status=404)
    _run(body)
