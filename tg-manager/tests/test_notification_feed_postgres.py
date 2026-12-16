"""Лента уведомлений мини-аппа: запись, чтение, отметка, чужой владелец.

Уведомления жили только сообщениями в личке бота: промотал чат — истории нет
нигде. Теперь каждое уведомление, прошедшее настройки владельца, попадает в
`notification_feed` (одна дверь — `db.notify_if_enabled`), а мини-апп
показывает ленту со счётчиком непрочитанного.

Живая база обязательна: заглушка пула не ловит ни связывание `$2::bigint[]`,
ни то, что `read_at IS NULL` действительно отбирает строки, — а именно на этом
классе ошибок продукт ломался молча (CLAUDE.md).

Запуск: INFRAGRAM_TEST_DSN=postgresql://postgres@127.0.0.1:5432/ci pytest …
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER, STRANGER = 990861, 990862
live = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")


def _run(body):
    async def go():
        import asyncpg
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer

        from services import mini_app_api as M
        from services import mini_app_notifications as NF

        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=3)
        orig = M._get_uid
        M._get_uid = lambda r: int(r.headers.get("X-Uid", OWNER))

        async def clean():
            await pool.execute(
                "DELETE FROM notification_feed WHERE owner_id = ANY($1::bigint[])",
                [OWNER, STRANGER])
        try:
            await clean()
            app = web.Application()
            NF.setup_routes(app, pool)
            client = TestClient(TestServer(app))
            await client.start_server()
            try:
                return await body(client, pool)
            finally:
                await client.close()
        finally:
            M._get_uid = orig
            try:
                await clean()
            finally:
                await pool.close()

    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(go())
    finally:
        loop.close()


@live
def test_notification_lands_in_the_feed_and_can_be_read():
    from database import db

    async def body(client, pool):
        # Запись идёт тем же путём, что в проде: через _feed_record, которую
        # зовёт notify_if_enabled сразу после проверки настроек.
        await db._feed_record(pool, OWNER, "notify_ops",
                              "<b>Операция завершена</b>\nПриглашено 12 из 20", None)
        await db._feed_record(pool, OWNER, "notify_error",
                              "⚠️ Аккаунт ограничен", "acc:1")
        await db._feed_record(pool, STRANGER, "notify_ops", "чужое", None)

        d = await (await client.get("/api/miniapp/notifications")).json()
        assert d["unread"] == 2, d
        assert [i["title"] for i in d["items"]] == ["⚠️ Аккаунт ограничен", "Операция завершена"]
        # Разметку Telegram снимает СЕРВЕР: экран вставляет текст как текст.
        assert "<b>" not in d["items"][1]["title"]
        assert d["items"][1]["body"] == "Приглашено 12 из 20"
        assert d["items"][1]["kind"] == "Операции" and d["items"][1]["icon"] == "⚙️"
        assert all(i["unread"] for i in d["items"])

        # Чужая лента в выдачу не попадает ни строкой.
        assert all("чужое" != i["title"] for i in d["items"])

        # Отбор по типу события.
        one = await (await client.get("/api/miniapp/notifications?pref=notify_error")).json()
        assert len(one["items"]) == 1 and one["items"][0]["pref"] == "notify_error"
        # Счётчик непрочитанного — по ВСЕЙ ленте, а не по срезу.
        assert one["unread"] == 2

        # Отметка одной строки.
        nid = d["items"][0]["id"]
        r = await (await client.post("/api/miniapp/notifications/read",
                                     json={"ids": [nid]})).json()
        assert r["unread"] == 1
        only = await (await client.get("/api/miniapp/notifications?unread=1")).json()
        assert [i["id"] for i in only["items"]] == [d["items"][1]["id"]]

        # «Прочитать всё».
        assert (await (await client.post("/api/miniapp/notifications/read",
                                         json={"all": True})).json())["unread"] == 0
    _run(body)


@live
def test_a_notification_carries_the_door_to_what_it_is_about():
    """«Операция #412 завершена» открывает саму операцию.

    Живая база обязательна: дверь лежит в jsonb, а asyncpg отдаёт jsonb
    СТРОКОЙ — на заглушке проверка подтвердила бы форму кода, а не то, что
    строка доедет до экрана разобранной.
    """
    from database import db

    async def body(client, pool):
        await db._feed_record(pool, OWNER, "notify_ops", "Операция #412 завершена",
                              None, {"fn": "openOpDetail", "arg": 412})
        await db._feed_record(pool, OWNER, "notify_ops", "Без двери", None, None)
        await db._feed_record(pool, OWNER, "notify_ops", "Чужая дверь", None,
                              {"fn": "eval", "arg": "1"})
        d = await (await client.get("/api/miniapp/notifications")).json()
        by_title = {i["title"]: i for i in d["items"]}
        assert by_title["Операция #412 завершена"]["link"] == {
            "fn": "openOpDetail", "arg": 412}, by_title
        assert by_title["Без двери"]["link"] is None
        assert by_title["Чужая дверь"]["link"] is None, (
            "имя функции приходит из базы — белый список и есть защита")
    _run(body)


@live
def test_stranger_cannot_read_or_mark_someones_feed():
    from database import db

    async def body(client, pool):
        await db._feed_record(pool, OWNER, "notify_ops", "мой отчёт", None)
        mine = await (await client.get("/api/miniapp/notifications")).json()
        nid = mine["items"][0]["id"]

        stranger = {"X-Uid": str(STRANGER)}
        d = await (await client.get("/api/miniapp/notifications", headers=stranger)).json()
        assert d["items"] == [] and d["unread"] == 0

        # Отметка чужой строки по её id ничего не меняет: скоуп держит ЗАПРОС.
        await client.post("/api/miniapp/notifications/read",
                          headers=stranger, json={"ids": [nid]})
        await client.post("/api/miniapp/notifications/read",
                          headers=stranger, json={"all": True})
        assert (await (await client.get("/api/miniapp/notifications")).json())["unread"] == 1
    _run(body)


@live
def test_feed_record_never_breaks_a_notification():
    """Запись в ленту fail-soft: уведомление дороже строки истории."""
    from database import db

    async def body(client, pool):
        class _Broken:
            async def execute(self, *a, **kw):
                raise RuntimeError("база недоступна")

        await db._feed_record(_Broken(), OWNER, "notify_ops", "текст", None)  # не бросает
        # Длинный текст режется, а не роняет вставку.
        await db._feed_record(pool, OWNER, "notify_ops", "я" * 5000, None)
        d = await (await client.get("/api/miniapp/notifications")).json()
        assert len(d["items"]) == 1
        assert len(d["items"][0]["title"]) <= 120
    _run(body)


def test_plain_text_keeps_the_owner_text():
    """Снятие разметки не должно съедать текст, который сам похож на тег."""
    from services.mini_app_notifications import plain_text, title_and_body

    assert plain_text("<b>Итог</b> 5/10") == "Итог 5/10"
    assert plain_text("цена &lt; 100 &amp; больше") == "цена < 100 & больше"
    assert plain_text('<a href="https://t.me/x">канал</a>') == "канал"
    assert title_and_body("Заголовок\nтело\nещё") == ("Заголовок", "тело\nещё")
    assert title_and_body("") == ("Уведомление", "")


@live
def test_older_unread_page_does_not_skip_rows_when_another_device_reads_them(monkeypatch):
    import asyncpg
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from services import mini_app_api
    from services.mini_app_auth import make_token

    owner, other = OWNER + 70, STRANGER + 70
    secret = "1:synthetic-notification-cursor"
    monkeypatch.setenv("BOT_TOKEN", secret)
    large_id = 9007199254740992
    total = 1200
    baseline = os.getenv("NOTIFICATION_PAGE_BASELINE") == "1"

    async def run():
        async with asyncpg.create_pool(DSN,min_size=2,max_size=7) as pool:
            # Equal timestamps force the exact bigint tie-breaker. The two
            # highest adjacent IDs cannot be represented distinctly as JS numbers.
            await pool.execute("""
                INSERT INTO notification_feed(id,owner_id,pref,text,created_at)
                SELECT $1::bigint+i,$2,'notify_ops',i::text,now()-interval '1 day'
                FROM generate_series(1,$3::int) i
                """,large_id,owner,total)
            await pool.execute("""
                INSERT INTO notification_feed(id,owner_id,pref,text,created_at)
                VALUES($1,$2,'notify_ops','Чужое',now()-interval '2 days')""",large_id,other)
            app = web.Application()
            mini_app_api.setup_routes(app,pool)
            endpoint="/api/miniapp/notifications"
            async with TestClient(TestServer(app)) as client:
                async def req(method,path="",*,uid=owner,**kwargs):
                    auth={"Authorization":"Bearer "+make_token(uid,secret)} if uid else {}
                    async with client.request(method,endpoint+path,headers=auth,**kwargs) as r:
                        return r.status,await r.json()

                params={"limit":"30","unread":"1","pref":"notify_ops"}
                code,first=await req("GET",params=params)
                assert code==200
                assert [int(r["title"]) for r in first["items"]]==list(range(total,total-30,-1))
                ids=[str(large_id+i) for i in range(total,total-8,-1)]
                code,read=await req("POST","/read",json={"ids":ids})
                assert code==200 and read["unread"]==total-8
                await pool.execute("""
                    INSERT INTO notification_feed(owner_id,pref,text)
                    VALUES($1,'notify_ops','Новое 1'),($1,'notify_ops','Новое 2')""",owner)
                code,old=await req("GET",params={**params,"offset":"30"})
                assert code==200
                expected=list(range(total-30,total-60,-1))
                old_titles=[int(row["title"]) for row in old["items"]]
                assert len(set(expected)-set(old_titles))==6
                if baseline:
                    print("baseline: offset skipped 6 requested older notifications after reads and arrivals")
                    return

                cursor=first["page"]["next_cursor"]
                assert cursor.endswith(","+str(large_id+total-29))
                code,second=await req("GET",params={**params,"before":cursor})
                assert code==200
                assert [int(row["title"]) for row in second["items"]]==expected
                assert len({row["id_text"] for row in first["items"]+second["items"]})==60
                assert (await req("GET",params={**params,"before":cursor},uid=None))[0]==401
                assert (await req("GET",params={**params,"before":cursor},uid=other))[1]["items"][0]["title"]=="Чужое"
                for bad in ("", "ABC", "2026-12-01T00:00:00+00:00,9223372036854775808"):
                    assert (await req("GET",params={**params,"before":bad}))[0]==400
                assert (await req("GET",params={**params,"before":cursor,"offset":"7"}))[0]==400
                assert (await req("POST","/read",json={"ids":[True,2**63,1.5]}))[0]==400
                assert (await req("POST","/read",json={"ids":[str(large_id)],"all":False}))[1]["unread"]==total-6
                assert await pool.fetchval("SELECT read_at IS NULL FROM notification_feed WHERE id=$1",large_id)

                current=second
                observed=expected.copy()
                while current["page"]["has_more"]:
                    code,current=await req("GET",params={**params,"before":current["page"]["next_cursor"]})
                    assert code==200
                    observed.extend(int(row["title"]) for row in current["items"])
                assert observed==list(range(total-30,0,-1))
                assert current["page"]["next_cursor"] is None
                assert [row["title"] for row in (await req("GET",params=params))[1]["items"][:2]]==["Новое 2","Новое 1"]

                print(f"offset missed 6; cursor missed 0 across {len(observed)} older records")

    asyncio.run(run())


@live
def test_old_security_alert_reaches_exact_owner_action_and_category():
    from database import db

    async def body(client, pool):
        await db._feed_record(pool, OWNER, "restriction", "Устройство", "foreign_sess:9007199254740993:abcd")
        await db._feed_record(pool, STRANGER, "restriction", "Чужой владелец", "foreign_sess:19:abcd")
        await db._feed_record(pool, OWNER, "op_complete", "Запуск", "start:412")
        payload = await (await client.get("/api/miniapp/notifications", params={"pref": "notify_error"})).json()
        assert [r["title"] for r in payload["items"]] == ["Устройство"]
        found = payload["items"][0]
        assert found["kind"] == "Ограничения и защита"
        assert found["link"] == {"fn": "openAccountSessions", "arg": "9007199254740993"}
        assert "abcd" not in str(found)

    _run(body)


@live
def test_exact_bigint_feed_id_marks_only_that_notification():
    async def body(client, pool):
        smaller = 2**53 + 4096
        exact = smaller + 1
        await pool.executemany(
            'INSERT INTO notification_feed(id,owner_id,pref,text) VALUES($1,$2,$3,$4)',
            [(smaller, OWNER, 'notify_ops', 'synthetic nearby'),
             (exact, OWNER, 'notify_ops', 'synthetic selected')])
        response = await client.get('/api/miniapp/notifications')
        assert response.status == 200
        feed = await response.json()
        assert {row['id_text'] for row in feed['items']} == {str(smaller), str(exact)}
        assert feed['unread'] == 2

        response = await client.post('/api/miniapp/notifications/read',
                                     json={'ids': [str(exact)]})
        assert response.status == 200
        assert (await response.json())['unread'] == 1
        response = await client.get('/api/miniapp/notifications?unread=1')
        assert response.status == 200
        assert [row['id_text'] for row in (await response.json())['items']] == [str(smaller)]

    _run(body)


@live
@pytest.mark.parametrize("selection", ["string", "integer", "object", "null", "mixed"])
def test_notification_mark_all_requires_unambiguous_signed_request(monkeypatch, selection):
    import asyncpg
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from services import mini_app_api
    from services.mini_app_auth import make_token

    owner, foreign = 990871, 990872
    secret = "123456:synthetic-notification-read"
    endpoint = "/api/miniapp/notifications/read"
    monkeypatch.setenv("BOT_TOKEN", secret)

    async def run():
        async with asyncpg.create_pool(DSN, min_size=1, max_size=3) as pool:
            async def clean():
                await pool.execute("DELETE FROM notification_feed WHERE owner_id=ANY($1::bigint[])",
                                   [owner, foreign])

            await clean()
            try:
                rows = await pool.fetch(
                    "INSERT INTO notification_feed(owner_id,pref,text) "
                    "VALUES($1,'notify_ops','first'),($1,'notify_ops','second'),"
                    "($2,'notify_ops','foreign') RETURNING id", owner, foreign)
                first, second, other = [r["id"] for r in rows]
                app = web.Application()
                mini_app_api.setup_routes(app, pool)
                auth = {"Authorization": "Bearer " + make_token(owner, secret)}

                async def unread():
                    values = await pool.fetch(
                        "SELECT id FROM notification_feed WHERE id=ANY($1::bigint[]) "
                        "AND read_at IS NULL ORDER BY id", [first, second, other])
                    return [r["id"] for r in values]

                async with TestClient(TestServer(app)) as client:
                    value = {"string": "false", "integer": 1, "object": {"enabled": False},
                             "null": None, "mixed": True}[selection]
                    request = {"all": value, "ids": [str(first)]}
                    async with client.post(endpoint, headers=auth, json=request) as response:
                        status, result = response.status, await response.json()
                    actual = await unread()
                    assert (status, actual) == (400, [first, second, other]), (status, result, actual)

                    async with client.post(endpoint, json={"all": True}) as response:
                        assert response.status == 401
                    assert await unread() == [first, second, other]

                    async with client.post(endpoint, headers=auth,
                                           json={"all": False, "ids": [str(first), str(other)]}) as response:
                        assert response.status == 200 and (await response.json())["unread"] == 1
                    assert await unread() == [second, other]

                    async with client.post(endpoint, headers=auth, json={"all": True}) as response:
                        assert response.status == 200 and (await response.json())["unread"] == 0
                    assert await unread() == [other]
            finally:
                await clean()

    asyncio.run(run())
