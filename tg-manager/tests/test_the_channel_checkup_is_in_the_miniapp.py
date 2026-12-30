"""Разбор открытого канала есть в мини-аппе, а не только в боте.

«Пришлите @канал — получите разбор» жило в `/check`: что мешает расти, в
какие часы читают, какой пост сработал лучше и три поста в его стиле. В
мини-аппе, ГЛАВНОМ интерфейсе (docs/INTENT.md, замысел 3), этого не было —
ни разбора, ни истории разборов, ни «веди канал сам» (замыслы 7, 8).

Сторожа: чужой разбор не читается, причина подсистемы отдаётся словами, а
не падением, и «посты ещё пишутся» названо вслух, а не молчанием.
"""
from __future__ import annotations

from pathlib import Path

from tests.miniapp_source import api_routes
from tests.miniapp_source import api_source

ROOT = Path(__file__).resolve().parents[1]
SRC = (ROOT / "services" / "mini_app_checkup.py").read_text("utf-8")
SVC = (ROOT / "services" / "channel_checkup.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "screens" / "app_operations.js").read_text("utf-8")


def _fn(src: str, name: str) -> str:
    i = src.index(name)
    start = src.index("\n", i) + 1
    indent = len(src[:i].rsplit("\n", 1)[-1])
    out = []
    for line in src[start:].splitlines():
        if line.strip() and len(line) - len(line.lstrip()) <= indent:
            break
        out.append(line)
    return "\n".join(out)


def _js_fn(name: str) -> str:
    i = JS.index(name)
    start = JS.index("{", i)
    depth = 0
    for j in range(start, len(JS)):
        if JS[j] == "{":
            depth += 1
        elif JS[j] == "}":
            depth -= 1
            if depth == 0:
                return JS[i:j + 1]
    raise AssertionError(f"не нашёл конец функции {name}")


def test_все_ручки_зарегистрированы() -> None:
    routes = api_routes()
    for path in ("/api/miniapp/checkups",
                 "/api/miniapp/checkup",
                 "/api/miniapp/checkup/{cid}",
                 "/api/miniapp/checkup/{cid}/posts",
                 "/api/miniapp/checkup/{cid}/admin"):
        assert path in routes, path


def test_модуль_подключён_к_приложению() -> None:
    api = api_source()
    assert "mini_app_checkup.setup_routes(app, pool)" in api
    assert "from services import mini_app_checkup" in api


def test_история_разборов_читается_своей_выборкой() -> None:
    reader = _fn(SVC, "async def recent(")
    assert "WHERE user_id=$1" in reader
    body = _fn(SRC, "async def checkups(")
    assert "_ck.recent(pool, uid, limit)" in body


def test_чужой_разбор_не_открывается() -> None:
    body = _fn(SRC, "async def _mine(")
    assert "_ck.get(pool, cid, uid)" in body
    assert "404" in body


def test_каждая_ручка_разбора_проходит_через_проверку_владельца() -> None:
    for name in ("async def checkup_one(", "async def checkup_posts(",
                 "async def checkup_admin("):
        assert "_mine(uid, request)" in _fn(SRC, name), name


def test_причина_подсистемы_не_падение() -> None:
    body = _fn(SRC, "async def checkup_make(")
    assert "_ck.CheckupError" in body
    assert "400" in body


def test_наружу_не_уходит_ссылка_поделиться() -> None:
    body = _fn(SRC, "def _out(")
    assert "token" not in body, "токен ссылки «поделиться» наружу не отдаётся"
    assert "snapshot" not in body, "сырой снимок страницы экрану не нужен"


def test_без_владельца_ручки_молчат() -> None:
    for name in ("async def checkups(", "async def checkup_make(",
                 "async def checkup_one(", "async def checkup_posts(",
                 "async def checkup_admin("):
        assert "Unauthorized" in _fn(SRC, name), name


def test_экран_разбирает_и_показывает_прошлые() -> None:
    run = _js_fn("async function ckRun(")
    assert "/api/miniapp/checkup'" in run
    assert "username" in run
    load = _js_fn("async function ckLoad(")
    assert "/api/miniapp/checkups" in load


def test_экран_говорит_что_посты_ещё_пишутся() -> None:
    body = _js_fn("async function ckPosts(")
    assert "pending" in body
    assert "занят" in body
    assert "taken" in body


def test_веди_канал_сам_спрашивает_и_называет_исход() -> None:
    body = _js_fn("async function ckAdmin(")
    assert "askConfirm(" in body
    for state in ("working", "searching", "need_account"):
        assert state in body, state


def test_блок_не_живёт_в_странице_первого_открытия() -> None:
    page = (ROOT / "mini_app" / "index.html").read_text("utf-8")
    assert "ckBox" not in page
    assert "ckMount()" in _js_fn("async function ckLoad(")
    assert "window['ckLoad']" in _js_fn("function openCompetitors(")
