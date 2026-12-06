"""След ИИ-комментинга виден владельцу — и только свой.

РАЗРЫВ. `ai_comment_posts` заполнялась с первого дня и не читалась НИ ОДНИМ
запросом: отметка ставится до отправки и нужна движку, чтобы второй запуск не
писал второй комментарий под тот же пост (`ON CONFLICT DO NOTHING`, результат
вставки и есть ответ «уже было»). Но сам владелец этот след не видел нигде —
ни где его аккаунты отметились, ни сколько раз, ни когда. Это самый
баноопасный след продукта: пара похожих реплик от аккаунтов одного владельца
под одним постом и есть подпись накрутки, и решать, идти ли в канал снова,
можно только зная, что там уже было.

ПОЧЕМУ ЖИВАЯ БАЗА. Запрос сводный (GROUP BY с четырьмя агрегатами и LEFT JOIN
по двум колонкам), а таблицей до этого круга не пользовался ни один SELECT —
её может просто не быть в накатанной схеме. Проверка текста запроса здесь не
доказывает ничего: ровно так обожглись на пересчёте доверия, где текст был
безупречен, а Postgres отбивал запрос целиком.

КАК ЗАПУСТИТЬ — см. докстринг tests/test_invite_e2e_postgres.py; переменная
та же, INFRAGRAM_TEST_DSN.
"""
from __future__ import annotations

import asyncio
import glob
import os
import re

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
pytestmark = pytest.mark.skipif(
    not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OWNER = 991862
STRANGER = 991863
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
    for uid in (OWNER, STRANGER):
        await p.execute("DELETE FROM ai_comment_posts WHERE owner_id=$1", uid)
        await p.execute("DELETE FROM managed_channels WHERE owner_id=$1", uid)


def _handler(pool):
    """Обработчик ручки следа, с настоящим пулом за ним."""
    from aiohttp import web
    from services import mini_app_growth

    app = web.Application()
    mini_app_growth.setup_routes(app, pool)
    for route in app.router.routes():
        info = route.resource.get_info() if route.resource else {}
        if (info.get("path") or info.get("formatter")) == "/api/miniapp/ai_comments/footprint":
            return route.handler
    raise AssertionError("ручка следа комментинга не зарегистрирована")


class _Req:
    def __init__(self, uid: int, query: dict | None = None):
        from multidict import CIMultiDict, MultiDict
        from yarl import URL

        self.method = "GET"
        self.path = "/api/miniapp/ai_comments/footprint"
        self.match_info = {}
        self.headers = CIMultiDict({"Authorization": f"Bearer {uid}"})
        self.query = MultiDict(query or {})
        self.query_string = URL(self.path).with_query(query or {}).query_string
        self.can_read_body = False
        self.rel_url = URL(self.path).with_query(query or {})
        self.url = URL("https://test.local" + self.path).with_query(query or {})
        self.cookies = {}
        self.scheme = "https"
        self.host = "test.local"


def _ask(pool, uid: int, query: dict | None = None) -> dict:
    import json as _json
    from unittest.mock import patch

    with patch("services.mini_app_api._get_uid", return_value=uid):
        handler = _handler(pool)
        resp = _run(handler(_Req(uid, query)))
    assert resp.status == 200, resp.text
    return _json.loads(resp.text)


def _seed(pool):
    _run(pool.execute(
        """INSERT INTO managed_channels(owner_id, acc_id, channel_id, title, username)
           VALUES($1, 1, -1001111111111, 'Свой канал', 'own_chan')
           ON CONFLICT DO NOTHING""", OWNER))
    rows = [
        (OWNER, -1001111111111, 10, 501),
        (OWNER, -1001111111111, 11, 501),
        (OWNER, -1002222222222, 20, 502),
        (STRANGER, -1003333333333, 30, 503),
    ]
    _run(pool.executemany(
        """INSERT INTO ai_comment_posts(owner_id, channel_id, post_id, op_id)
           VALUES($1,$2,$3,$4) ON CONFLICT DO NOTHING""", rows))


def test_the_footprint_counts_by_channel_and_names_the_own_one(pool):
    _seed(pool)
    data = _ask(pool, OWNER)
    rows = {int(c["channel_id"]): c for c in data["channels"]}
    assert set(rows) == {-1001111111111, -1002222222222}, (
        "свод не по каналам или в него попал чужой канал")
    own = rows[-1001111111111]
    assert own["comments"] == 2, "два комментария под одним каналом не сложились"
    assert own["username"] == "own_chan" and own["title"] == "Свой канал", (
        "у своего канала не подставилось название — владелец читает голый id")
    assert own["last_op_id"] == 501, "не видно, какая операция отметилась последней"
    other = rows[-1002222222222]
    assert other["comments"] == 1
    assert other["username"] is None and other["title"] is None, (
        "у чужого канала выдумано название — такого в базе нет")
    assert data["total"] == 2 and data["posts_total"] == 3, (
        "итоги считаются не по той же выборке")


def test_a_stranger_does_not_see_my_footprint(pool):
    _seed(pool)
    data = _ask(pool, STRANGER)
    ids = [int(c["channel_id"]) for c in data["channels"]]
    assert ids == [-1003333333333], f"посторонний видит чужой след: {ids}"
    assert data["posts_total"] == 1


def test_the_page_is_honest_about_what_is_left(pool):
    _seed(pool)
    first = _ask(pool, OWNER, {"limit": "1", "offset": "0"})
    assert len(first["channels"]) == 1
    assert first["total"] == 2, "итог равен длине куска — страница врёт"
    assert first["page"]["has_more"] is True
    second = _ask(pool, OWNER, {"limit": "1", "offset": "1"})
    assert len(second["channels"]) == 1
    assert second["page"]["has_more"] is False
    assert {int(c["channel_id"]) for c in first["channels"] + second["channels"]} == {
        -1001111111111, -1002222222222}, "страницы пропустили или повторили канал"


def test_an_empty_owner_gets_an_empty_list_not_an_error(pool):
    data = _ask(pool, 991864)
    assert data["channels"] == [] and data["total"] == 0 and data["posts_total"] == 0
