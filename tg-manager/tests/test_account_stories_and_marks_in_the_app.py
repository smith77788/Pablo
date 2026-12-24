"""Сторис аккаунта, метки и предупреждения — в мини-аппе (S3, «аккаунты»).

В боте у аккаунта были «📖 Сторис» (список, выгрузка, удаление всех) и в его
CRM метки с предупреждениями. В мини-аппе их не было. Теперь карточка
аккаунта открывает оба окна, а сервер делает то же, что бот: читает и удаляет
истории через story_manager на транспорте аккаунта и пишет labels/warnings.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from aiohttp import web

from services import mini_app_account_extras as X
from services import mini_app_api as M

APP = Path(__file__).resolve().parents[1] / "mini_app"
UID, ACC = 770031, 41


class _Pool:
    def __init__(self, alive=True, row=None):
        self.calls = []
        self._alive, self._row = alive, row

    async def fetchval(self, q, *a):
        self.calls.append((q, a))
        return 1 if self._alive else None

    async def fetchrow(self, q, *a):
        self.calls.append((q, a))
        return self._row


class _Req:
    def __init__(self, body=None):
        self.match_info = {"acc_id": str(ACC)}
        self._body = body
        self.headers = {}
        self.rel_url = type("U", (), {"query": {}})()
        self.query = {}
        self.query_string = ""

    async def json(self):
        return self._body


def _handler(pool, method, path):
    app = web.Application()
    X.setup_routes(app, pool)
    for r in app.router.routes():
        info = r.resource.get_info() if r.resource else {}
        if r.method == method and (info.get("formatter") or info.get("path")) == path:
            return r.handler
    raise AssertionError(path)


def _call(monkeypatch, pool, method, path, body=None):
    monkeypatch.setattr(M, "_get_uid", lambda r: UID)
    resp = asyncio.run(_handler(pool, method, path)(_Req(body)))
    return resp.status, json.loads(resp.body.decode("utf-8"))


def _canonical(monkeypatch, seen):
    from database import db

    async def _load(pool, acc_id, owner_id):
        seen.append((acc_id, owner_id))
        return {"id": acc_id, "session_str": "s" * 40, "owner_id": owner_id}
    monkeypatch.setattr(db, "get_account_for_telethon", _load)


def test_stories_are_read_on_the_account_transport(monkeypatch):
    from services import story_manager
    seen, got = [], {}

    async def _fetch(session, _acc=None):
        got["acc"] = _acc
        return {"ok": True, "stories": [{"id": 7, "media_type": "photo", "caption": "x",
                                         "date": None, "pinned": True}]}
    _canonical(monkeypatch, seen)
    monkeypatch.setattr(story_manager, "fetch_stories", _fetch)
    st, d = _call(monkeypatch, _Pool(), "GET", "/api/miniapp/account/{acc_id}/stories")
    assert st == 200 and d["stories"][0]["id"] == 7
    # Транспорт — канонический загрузчик, как у консоли: иначе другой выход
    # и AUTH_KEY_DUPLICATED.
    assert seen == [(ACC, UID)] and got["acc"]["owner_id"] == UID
    assert "session_str" not in json.dumps(d)


def test_a_switched_off_account_is_not_touched(monkeypatch):
    from services import story_manager
    seen = []
    _canonical(monkeypatch, seen)

    async def _never(*a, **k):
        raise AssertionError("выключенный аккаунт не трогаем")
    monkeypatch.setattr(story_manager, "delete_stories", _never)
    st, d = _call(monkeypatch, _Pool(alive=False), "POST",
                  "/api/miniapp/account/{acc_id}/stories/delete_all", {})
    assert st == 400 and "выключен" in d["error"] and not seen


def test_delete_all_reports_how_many(monkeypatch):
    from services import story_manager
    _canonical(monkeypatch, [])

    async def _delete(session, ids=None, _acc=None):
        assert ids is None
        return {"ok": True, "deleted": 3}
    monkeypatch.setattr(story_manager, "delete_stories", _delete)
    st, d = _call(monkeypatch, _Pool(), "POST",
                  "/api/miniapp/account/{acc_id}/stories/delete_all", {})
    assert st == 200 and d["deleted"] == 3


def test_a_telegram_failure_is_said_not_swallowed(monkeypatch):
    from services import story_manager
    _canonical(monkeypatch, [])

    async def _fail(session, _acc=None):
        return {"ok": False, "stories": [], "error": "сессия истекла"}
    monkeypatch.setattr(story_manager, "fetch_stories", _fail)
    st, d = _call(monkeypatch, _Pool(), "GET", "/api/miniapp/account/{acc_id}/stories")
    assert st == 400 and "сессия аккаунта истекла" in d["error"]


def test_marks_are_cleaned_and_scoped_to_the_owner(monkeypatch):
    pool = _Pool(row={"labels": ["основной"], "warnings": ["частые флуды"]})
    st, d = _call(monkeypatch, pool, "POST", "/api/miniapp/account/{acc_id}/marks",
                  {"labels": ["  основной ", "основной", "", 5], "warnings": ["частые   флуды"]})
    assert st == 200 and d["labels"] == ["основной"]
    q, a = pool.calls[-1]
    assert "WHERE id=$1 AND owner_id=$2" in q
    assert a == (ACC, UID, ["основной"], ["частые флуды"])


def test_a_missing_field_is_left_as_it_was(monkeypatch):
    pool = _Pool(row={"labels": [], "warnings": ["x"]})
    st, _ = _call(monkeypatch, pool, "POST", "/api/miniapp/account/{acc_id}/marks",
                  {"labels": []})
    assert st == 200
    assert pool.calls[-1][1][3] is None  # warnings не трогаем
    st, _ = _call(monkeypatch, pool, "POST", "/api/miniapp/account/{acc_id}/marks", {})
    assert st == 400


def test_marks_have_limits():
    many = [f"m{i}" for i in range(40)]
    assert len(X.clean_marks(many, 50)) == X.MAX_MARKS
    assert X.clean_marks(["я" * 80], 50) == ["я" * 50]
    assert X.clean_marks("не список", 50) is None


def test_the_account_card_opens_both_windows():
    card = (APP / "screens" / "app_accounts.js").read_text(encoding="utf-8")
    assert "accExtras('openAccountStories'," in card
    assert "accExtras('openAccountMarks'," in card
    mod = (APP / "account_extras.js").read_text(encoding="utf-8")
    for fn in ("openAccountStories", "openAccountMarks"):
        assert f"export async function {fn}(" in mod
    for path in ("/stories'", "/stories/export'", "/stories/delete_all'", "/marks'"):
        assert path in mod
    # Удаление необратимо — только после подтверждения.
    assert mod.index("askConfirm(") < mod.index("/stories/delete_all'")


# ── Оживление ресурсов: удалить законченную сессию (в боте «🗑») ─────────────

def test_only_a_finished_activity_session_can_be_deleted(monkeypatch):
    from services import mini_app_resource_activity as RA

    class _P:
        def __init__(self, row):
            self.row, self.q = row, None

        async def fetchrow(self, q, *a):
            self.q = (q, a)
            return self.row

    def _del(pool):
        monkeypatch.setattr(M, "_get_uid", lambda r: UID)
        app = web.Application()
        RA.setup_routes(app, pool)
        for r in app.router.routes():
            info = r.resource.get_info() if r.resource else {}
            if r.method == "DELETE" and info.get("formatter") == "/api/miniapp/resource_activity/{session_id}":
                req = _Req()
                req.match_info = {"session_id": "9"}
                resp = asyncio.run(r.handler(req))
                return resp.status, json.loads(resp.body.decode("utf-8"))
        raise AssertionError("route")

    pool = _P({"id": 9, "status": None})
    st, d = _del(pool)
    assert st == 200 and d["deleted"] == 9
    q, a = pool.q
    assert "status IN ('cancelled', 'completed')" in q and "owner_id=$2" in q and a == (9, UID)
    st, d = _del(_P({"id": None, "status": "active"}))
    assert st == 409 and "отмените" in d["error"]
    st, _ = _del(_P({"id": None, "status": None}))
    assert st == 404
    js = (APP / "screens" / "resource_activity.js").read_text(encoding="utf-8")
    assert "ractDelete(" in js and js.index("askConfirm(", js.index("async function ractDelete")) \
        < js.index("method: 'DELETE'")
