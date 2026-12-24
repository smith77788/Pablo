"""Проекты пространств на живой базе, через настоящие маршруты мини-аппа.

Доказываем: изоляцию владельцев по каждой ручке, сведение параллельных правок,
сохранность работы при конфликте, запись в сообщество без затирания чужих
правок, точечную отмену и честное «подтверждено Telegram» — только по журналу.
"""
from __future__ import annotations

import asyncio
import json
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
A, B = 993561, 993562
CHAT = -1009935610001
pytestmark = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")


def _run(body):
    """Свой цикл, пул и сервер на тест; данные владельцев вычищаются до и после."""
    async def go():
        import asyncpg
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer

        from services import mini_app_api, mini_app_spaces
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=6)
        who = {"uid": A}
        old, mini_app_api._get_uid = mini_app_api._get_uid, lambda request: who["uid"]
        app = web.Application()
        mini_app_spaces.setup_routes(app, pool)
        client = TestClient(TestServer(app))

        async def clean():
            await pool.execute("DELETE FROM sp_projects WHERE owner_id = ANY($1::bigint[])", [A, B])
            await pool.execute("DELETE FROM cb_communities WHERE owner_id = ANY($1::bigint[])", [A, B])
            await pool.execute("DELETE FROM operation_queue WHERE owner_id = ANY($1::bigint[])", [A, B])
            await pool.execute("DELETE FROM cb_templates WHERE owner_id = ANY($1::bigint[])", [A, B])

        async def call(method, path="", data=None, status=200, uid=A):
            who["uid"] = uid
            r = await client.request(method, "/api/miniapp/spaces" + path, json=data)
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


def _set(i, f, v):
    return {"op": "set", "id": i, "field": f, "value": v}


async def _community(pool, owner=A):
    from services import community_builder as cb
    return (await cb.create_community(pool, owner, CHAT, "marketplace"))["id"]


TEXT = "Маркетплейс дизайнеров: услуги, заявки, отзывы, без спама"


def test_describe_create_edit_and_see_it_everywhere():
    async def body(call, pool):
        draft = (await call("POST", "/compile", {"text": TEXT}))["draft"]
        assert not [f for f in draft["findings"] if f["level"] == "error"]
        assert await pool.fetchval("SELECT COUNT(*) FROM sp_projects WHERE owner_id=$1", A) == 0, "просмотр ничего не пишет"
        pid = (await call("POST", "", {"text": TEXT}))["id"]
        st = await call("GET", f"/{pid}")
        ops = [_set("s:offers", "title", "Витрина")]
        seen = await call("POST", f"/{pid}/preview", {"ops": ops})
        assert any("Витрина" in c["text"] for c in seen["changes"])
        assert (await call("GET", f"/{pid}"))["head"] == st["head"], "предпросмотр не создаёт версию"
        await call("POST", f"/{pid}/edit", {"head": st["head"], "ops": ops, "reason": "понятнее"})
        text = await call("GET", f"/{pid}/script")
        assert "Витрина [offers]" in text["text"]
        await call("POST", f"/{pid}/edit", {"head": text["head"], "text": text["text"].replace("Витрина [offers]", "Лавка [offers]")})
        st = await call("GET", f"/{pid}")
        assert st["space"]["nodes"]["s:offers"]["title"] == "Лавка"
        log = (await call("GET", f"/{pid}/history"))["versions"]
        assert [v["source"] for v in log] == ["owner", "owner", "intent"] and log[1]["reason"] == "понятнее"
        await call("POST", f"/{pid}/edit", {"head": st["head"], "ops": [_set("guard", "owner_id", 1)]}, 400)
    _run(body)


def test_foreign_owner_gets_404_from_every_door():
    async def body(call, pool):
        cid = await _community(pool)
        pid = (await call("POST", "", {"community_id": cid}))["id"]
        head = (await call("GET", f"/{pid}"))["head"]
        await call("POST", f"/{pid}/fact", {"key": "цена", "value": "100"})
        p = f"/{pid}"
        doors = [("GET", p, None), ("DELETE", p, None), ("GET", p + "/script", None), ("GET", p + "/advice", None),
                 ("GET", p + "/history", None), ("GET", p + "/fact/history?key=цена", None),
                 ("POST", p + "/preview", {"ops": []}), ("POST", p + "/edit", {"head": head, "ops": []}),
                 ("POST", p + "/reject", {"id": "x"}), ("POST", p + "/undo", {"head": head, "version": head}),
                 ("POST", p + "/restore", {"head": head, "version": head}), ("POST", p + "/branch", {}),
                 ("POST", p + "/branch/delete", {"name": "x"}), ("POST", p + "/merge", {"from": "x"}),
                 ("POST", p + "/fact", {"key": "a", "value": "b"}), ("POST", p + "/fact/delete", {"key": "цена"}),
                 ("POST", p + "/apply", {"head": head}), ("POST", p + "/pull", {}), ("POST", p + "/template", {}), ("GET", p + "/life", None)]
        from services import mini_app_flows  # noqa: F401 — маршруты подключаются через него
        from tests.miniapp_routes import registered_routes
        real = {r for r in registered_routes() if "/spaces/{pid}" in r and not r.startswith("HEAD")}
        assert len(real) == len(doors), "новая ручка проекта не проверена на чужого владельца"
        for method, path, data in doors:
            await call(method, path, data, 404, uid=B)
        await call("POST", "", {"community_id": cid}, 404, uid=B)
        assert not (await call("GET", "", uid=B))["projects"]
        mine = (await call("POST", "", {"text": TEXT}, uid=B))["id"]
        h = (await call("GET", f"/{mine}", uid=B))["head"]
        await call("POST", f"/{mine}/apply", {"head": h, "community_id": cid}, 404, uid=B)
        await call("POST", f"/{mine}/restore", {"head": h, "version": head}, 404, uid=B)
        assert (await call("GET", p))["head"] == head
    _run(body)


def test_parallel_edits_are_joined_and_conflict_keeps_the_work():
    async def body(call, pool):
        pid = (await call("POST", "", {"text": TEXT}))["id"]
        head = (await call("GET", f"/{pid}"))["head"]
        got = await asyncio.gather(
            call("POST", f"/{pid}/edit", {"head": head, "ops": [_set("s:offers", "title", "Витрина")]}),
            call("POST", f"/{pid}/edit", {"head": head, "ops": [_set("s:requests", "title", "Спрос")]}))
        assert sorted(g["merged"] for g in got) == [False, True]
        st = await call("GET", f"/{pid}")
        n = st["space"]["nodes"]
        assert (n["s:offers"]["title"], n["s:requests"]["title"]) == ("Витрина", "Спрос")
        r = await call("POST", f"/{pid}/edit", {"head": head, "ops": [_set("s:offers", "title", "Лавка")]})
        assert r["branch"] != "main" and r["conflicts"][0]["ours"] == "Витрина"
        assert (await call("GET", f"/{pid}"))["space"]["nodes"]["s:offers"]["title"] == "Витрина"
        look = await call("POST", f"/{pid}/merge", {"from": r["branch"]})
        ref = look["conflicts"][0]["ref"]
        await call("POST", f"/{pid}/merge", {"from": r["branch"], "save": True, "heads": look["heads"]}, 400)
        await call("POST", f"/{pid}/merge", {"from": r["branch"], "save": True, "heads": [1, 2], "choose": {ref: "theirs"}}, 400)
        await call("POST", f"/{pid}/merge", {"from": r["branch"], "save": True, "heads": look["heads"], "choose": {ref: "theirs"}})
        n = (await call("GET", f"/{pid}"))["space"]["nodes"]
        assert (n["s:offers"]["title"], n["s:requests"]["title"]) == ("Лавка", "Спрос")
    _run(body)


def test_undo_one_old_decision_keeps_later_work():
    async def body(call, pool):
        pid = (await call("POST", "", {"text": TEXT}))["id"]
        h0 = (await call("GET", f"/{pid}"))["head"]
        h1 = (await call("POST", f"/{pid}/edit", {"head": h0, "ops": [_set("s:offers", "title", "Витрина")]}))["head"]
        h2 = (await call("POST", f"/{pid}/edit", {"head": h1, "ops": [{"op": "del", "id": "s:requests"}]}))["head"]
        h3 = (await call("POST", f"/{pid}/undo", {"head": h2, "version": h1}))["head"]
        n = (await call("GET", f"/{pid}"))["space"]["nodes"]
        assert n["s:offers"]["title"] == "Предложения" and "s:requests" not in n
        h4 = (await call("POST", f"/{pid}/restore", {"head": h3, "version": h0, "node": "s:requests"}))["head"]
        assert "s:requests" in (await call("GET", f"/{pid}"))["space"]["nodes"]
        h5 = (await call("POST", f"/{pid}/edit", {"head": h4, "ops": [_set("s:offers", "title", "Лавка")]}))["head"]
        await call("POST", f"/{pid}/edit", {"head": h5, "ops": [_set("s:offers", "title", "Базар")]})
        cur = (await call("GET", f"/{pid}"))["head"]
        await call("POST", f"/{pid}/undo", {"head": cur, "version": h5}, 400)
    _run(body)


def test_apply_never_overwrites_edits_made_in_the_community():
    from services import community_builder as cb

    async def body(call, pool):
        cid = await _community(pool)
        pid = (await call("POST", "", {"community_id": cid}))["id"]
        assert (await call("POST", "", {"community_id": cid}))["id"] == pid, "второй проект на то же сообщество"
        st = await call("GET", f"/{pid}")
        assert not st["truth"]["changed"] and st["truth"]["counts"]["live"] == 0
        h = (await call("POST", f"/{pid}/edit", {"head": st["head"], "ops": [_set("s:offers", "title", "Витрина")]}))["head"]
        # Владелец правит сообщество старым редактором.
        cfg = (await cb.get_community(pool, A, cid))["config"]
        cfg["rules"] = "Правила из редактора"
        await cb.save_config(pool, A, cid, cfg)
        assert (await call("GET", f"/{pid}"))["truth"]["drift"]
        await call("POST", f"/{pid}/apply", {"head": h}, 400)
        assert (await call("POST", f"/{pid}/pull", {}))["merged"]
        st = await call("GET", f"/{pid}")
        assert st["space"]["nodes"]["rules"]["text"] == "Правила из редактора"
        assert st["space"]["nodes"]["s:offers"]["title"] == "Витрина"
        await call("POST", f"/{pid}/apply", {"head": st["head"]})
        cfg = (await cb.get_community(pool, A, cid))["config"]
        assert cfg["rules"] == "Правила из редактора" and "Витрина" in [s["title"] for s in cfg["sections"]]
        # Спорная правка: лежит черновиком, и запись проекта её не затирает.
        cfg["rules"] = "Ещё правка"
        await cb.save_config(pool, A, cid, cfg)
        h = (await call("POST", f"/{pid}/edit", {"head": st["head"], "ops": [_set("rules", "text", "Моя")]}))["head"]
        r = await call("POST", f"/{pid}/pull", {})
        assert not r["merged"] and r["conflicts"]
        await call("POST", f"/{pid}/apply", {"head": h}, 400)
        assert (await cb.get_community(pool, A, cid))["config"]["rules"] == "Ещё правка"
        look = await call("POST", f"/{pid}/merge", {"from": r["branch"]})
        m = await call("POST", f"/{pid}/merge", {"from": r["branch"], "save": True, "heads": look["heads"],
                                                "choose": {c["ref"]: "ours" for c in look["conflicts"]}})
        await call("POST", f"/{pid}/apply", {"head": m["head"]})
        assert (await cb.get_community(pool, A, cid))["config"]["rules"] == "Моя"
    _run(body)


def test_confirmed_means_the_deploy_journal_says_so():
    from services import community_builder as cb

    async def body(call, pool):
        cid = await _community(pool)
        pid = (await call("POST", "", {"community_id": cid}))["id"]
        cfg = (await cb.get_community(pool, A, cid))["config"]
        items = {i.key: i for i in cb.build_items(cfg)}
        it = items["topic:offers"]
        await cb._record(pool, cid, it.key, it.kind, h=it.hash, thread_id=5)
        await cb._claim(pool, cid, items["topic:requests"], 1)
        t = (await call("GET", f"/{pid}"))["truth"]
        assert (t["counts"]["live"], t["counts"]["stuck"], t["counts"]["idea"]) == (1, 1, 0)
        h = (await call("GET", f"/{pid}"))["head"]
        await call("POST", f"/{pid}/edit", {"head": h, "ops": [_set("s:offers", "title", "Витрина")]})
        t = (await call("GET", f"/{pid}"))["truth"]
        assert t["counts"]["live"] == 0 and t["counts"]["idea"] > 0
    _run(body)


def test_facts_block_and_feed_the_community():
    from services import community_builder as cb

    async def body(call, pool):
        cid = await _community(pool)
        pid = (await call("POST", "", {"community_id": cid}))["id"]
        h = (await call("GET", f"/{pid}"))["head"]
        h = (await call("POST", f"/{pid}/edit", {"head": h, "ops": [_set("s:offers", "purpose", "Взнос {{взнос}} ₽")]}))["head"]
        await call("POST", f"/{pid}/apply", {"head": h}, 400)
        await call("POST", f"/{pid}/fact", {"key": "Взнос", "value": "500", "valid_days": 30})
        await call("POST", f"/{pid}/apply", {"head": h})
        assert "Взнос 500 ₽" in json.dumps((await cb.get_community(pool, A, cid))["config"], ensure_ascii=False)
        await call("POST", f"/{pid}/fact", {"key": "взнос", "value": "700", "valid_days": 30})
        st = await call("GET", f"/{pid}")
        assert st["truth"]["changed"] and st["facts"][0]["revision"] == 2 and st["head"] == h
        await pool.execute("UPDATE sp_facts SET checked_on=CURRENT_DATE-31 WHERE project_id=$1", pid)
        assert (await call("GET", f"/{pid}"))["facts"][0]["status"] == "stale"
        log = (await call("GET", f"/{pid}/fact/history?key=взнос"))["fact_log"]
        assert [x["value"] for x in log] == ["700", "500"]
        await call("POST", f"/{pid}/fact/delete", {"key": "взнос"})
        assert (await call("GET", f"/{pid}"))["facts"][0]["status"] == "missing"
    _run(body)


def test_advice_reject_template_and_archive():
    async def body(call, pool):
        pid = (await call("POST", "", {"text": TEXT}))["id"]
        h = (await call("GET", f"/{pid}"))["head"]
        h = (await call("POST", f"/{pid}/edit", {"head": h, "ops": [_set("commands", "enabled", False)]}))["head"]
        await call("POST", f"/{pid}/template", {}, 400)
        opts = (await call("GET", f"/{pid}/advice"))["options"]
        await call("POST", f"/{pid}/reject", {"id": opts[-1]["id"]})
        left = (await call("GET", f"/{pid}/advice"))["options"]
        assert opts[-1]["id"] not in [o["id"] for o in left]
        await call("POST", f"/{pid}/edit", {"head": h, "ops": opts[0]["ops"], "advice": True})
        t = await call("POST", f"/{pid}/template", {})
        assert await pool.fetchval("SELECT 1 FROM cb_templates WHERE owner_id=$1 AND key=$2", A, t["key"])
        await call("DELETE", f"/{pid}")
        await call("GET", f"/{pid}", None, 404)
        await call("GET", "/abc", None, 404)
        await call("GET", "/99999999999999999999", None, 404)
    _run(body)


def test_group_born_from_project_links_itself_and_only_to_its_owner():
    from services import community_builder as cb

    async def body(call, pool):
        pid = (await call("POST", "", {"text": TEXT}))["id"]
        t = await call("POST", f"/{pid}/template", {})
        st = await call("GET", f"/{pid}")
        assert t["title"] and st["truth"]["community"] is None and st["truth"]["creating"] is None
        op = await pool.fetchval(
            "INSERT INTO operation_queue(owner_id, op_type, status, params) VALUES($1,'community_create_group','running',$2::jsonb) RETURNING id",
            A, json.dumps({"template_key": t["key"]}))
        assert (await call("GET", f"/{pid}"))["truth"]["creating"]["active"]
        await call("POST", f"/{pid}/template", {}, 400)     # вторая группа, пока создаётся первая
        await pool.execute("UPDATE operation_queue SET status='failed', result=$2::jsonb WHERE id=$1", op,
                           json.dumps({"summary": "Группа не создана: лимит"}))
        run = (await call("GET", f"/{pid}"))["truth"]["creating"]
        assert not run["active"] and "лимит" in run["note"]
        # Чужое сообщество с тем же ключом шаблона проект не присваивает.
        await cb.create_community(pool, B, CHAT, t["key"], config=await cb.get_template(pool, A, t["key"]))
        assert (await call("GET", f"/{pid}"))["truth"]["community"] is None
        com = await cb.create_community(pool, A, CHAT - 1, t["key"], overrides={"title": t["title"]})
        truth = (await call("GET", f"/{pid}"))["truth"]
        assert truth["community"]["id"] == com["id"] and not truth["drift"] and not truth["changed"], "только что созданная группа равна проекту"
        await pool.execute("UPDATE sp_projects SET community_id=NULL WHERE id=$1", pid)
        await pool.execute("DELETE FROM cb_communities WHERE id=$1", com["id"])
        # Пока группа создавалась, владелец продолжил править проект.
        head = (await call("GET", f"/{pid}"))["head"]
        await call("POST", f"/{pid}/edit", {"head": head, "ops": [_set("s:offers", "title", "Витрина")]})
        com = await cb.create_community(pool, A, CHAT, t["key"], overrides={"title": t["title"]})
        st = await call("GET", f"/{pid}")
        assert st["truth"]["community"]["id"] == com["id"] and not st["truth"]["drift"] and st["truth"]["changed"]
        assert (await call("GET", ""))["projects"][0]["community_id"] == com["id"]
        await call("POST", f"/{pid}/apply", {"head": st["head"]})
        assert not (await call("GET", f"/{pid}"))["truth"]["changed"]
        await call("POST", f"/{pid}/template", {}, 400)
    _run(body)


def test_old_community_is_not_adopted():
    from services import community_builder as cb

    async def body(call, pool):
        pid = (await call("POST", "", {"text": TEXT}))["id"]
        t = await call("POST", f"/{pid}/template", {})
        com = await cb.create_community(pool, A, CHAT, t["key"])
        await pool.execute("UPDATE cb_communities SET created_at=now()-interval '1 day' WHERE id=$1", com["id"])
        assert (await call("GET", f"/{pid}"))["truth"]["community"] is None
    _run(body)


def test_life_reads_real_counters_and_offers_a_fix():
    from services import community_builder as cb
    from services import community_society as soc

    async def body(call, pool):
        cid = await _community(pool)
        pid = (await call("POST", "", {"community_id": cid}))["id"]
        items = {i.key: i for i in cb.build_items((await cb.get_community(pool, A, cid))["config"])}
        for n, key in enumerate(("topic:offers", "topic:deals_feedback")):
            await cb._record(pool, cid, key, "topic", h=items[key].hash, thread_id=5 + n)
        await soc.record_activity(pool, cid, 5, messages=80)
        r = await call("GET", f"/{pid}/life")
        assert not r["enough"] and not r["findings"], "по одному дню выводов нет"
        await pool.execute("INSERT INTO cb_activity_daily(community_id, day, thread_id, messages) VALUES($1, CURRENT_DATE-20, 5, 9)", cid)
        r = await call("GET", f"/{pid}/life")
        quiet = [f for f in r["findings"] if f["code"] == "silent"]
        assert r["total"] == 89 and [f["nodes"] for f in quiet] == [["s:deals_feedback"]]
        seen = await call("POST", f"/{pid}/preview", {"ops": quiet[0]["fixes"][0]["ops"]})
        assert seen["changes"]
    _run(body)


def test_restore_shows_consequences_first():
    async def body(call, pool):
        pid = (await call("POST", "", {"text": TEXT}))["id"]
        first = (await call("GET", f"/{pid}"))["head"]
        h = (await call("POST", f"/{pid}/edit", {"head": first, "ops": [_set("s:offers", "title", "Витрина")]}))["head"]
        seen = await call("POST", f"/{pid}/preview", {"version": first})
        assert len(seen["changes"]) == 1 and (await call("GET", f"/{pid}"))["head"] == h
        await call("POST", f"/{pid}/preview", {"version": 1 << 40}, 404)
    _run(body)
