"""CRM: сводка, книга продаж, паспорт, архив, QR и сайт — в мини-аппе.

Раньше всё это было только в боте: недельная сводка и книга продаж приходили
сообщениями (с кнопками «Паспорт бизнеса» и «Все данные CRM»), QR для кассы —
по /qr, сайт — по /site, а выключить сводку, книгу или сигнал о недовольном
клиенте можно было только кнопкой под сообщением. Теперь те же функции
сервисов зовутся из мини-аппа (services/mini_app_crm_tools.py,
mini_app/crm_tools.js, вход — «⋯» в Клиентах).
"""
from __future__ import annotations

import asyncio
import json
import os
from datetime import date
from pathlib import Path

import pytest
from aiohttp import web

from services import mini_app_api as M
from services import mini_app_crm_tools as T

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "mini_app"
DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
UID = 771093


class _Req:
    def __init__(self, body=None, query=None):
        self._body = body
        self.headers = {}
        self.query = query or {}
        self.match_info = {}
        self.method = "POST" if body is not None else "GET"

    async def json(self):
        if self._body is None:
            raise ValueError("no body")
        return self._body


def _handler(method, path, pool=None):
    app = web.Application()
    T.setup_routes(app, pool or object())
    for r in app.router.routes():
        info = r.resource.get_info() if r.resource else {}
        if r.method == method and (info.get("formatter") or info.get("path")) == path:
            return r.handler
    raise AssertionError(path)


def _call(monkeypatch, method, path, body=None, query=None, pool=None, uid=UID):
    monkeypatch.setattr(M, "_get_uid", lambda r: uid)
    resp = asyncio.run(_handler(method, path, pool)(_Req(body, query)))
    return resp


def _json(resp):
    return json.loads(resp.body.decode("utf-8"))


# ── чистые ──────────────────────────────────────────────────────────────

def test_plain_strips_bot_html_and_unescapes():
    assert T.plain("<b>Сайт</b>\nНазвание: Чай &amp; кофе") == "Сайт\nНазвание: Чай & кофе"
    assert T.plain(None) == ""


def test_recent_months_cross_the_new_year():
    assert T.recent_months(date(2027, 2, 10)) == ["2027-01", "2026-12", "2026-11"]


def test_parse_month_takes_only_a_real_month():
    assert T.parse_month("2026-11") == date(2026, 11, 1)
    for bad in ("2026-13", "26-11", "2026-11-01", "", None, "1999-01"):
        assert T.parse_month(bad) is None


# ── ручки ───────────────────────────────────────────────────────────────

def test_every_route_needs_a_session(monkeypatch):
    for method, path, body in (("GET", "/api/miniapp/crm/tools", None),
                               ("POST", "/api/miniapp/crm/tools/toggle", {"key": "weekly", "on": True}),
                               ("GET", "/api/miniapp/crm/tools/weekly", None),
                               ("GET", "/api/miniapp/crm/tools/qr", None),
                               ("POST", "/api/miniapp/crm/tools/site", {"published": True}),
                               ("GET", "/api/miniapp/crm/tools/export.zip", None)):
        assert _call(monkeypatch, method, path, body, uid=None).status == 401


def test_toggle_calls_the_same_switch_as_the_bot_button(monkeypatch):
    seen = []
    from services import crm_aftercare, crm_mentor, crm_sales_book, crm_weekly

    def rec(name):
        async def f(pool, owner_id, on):
            seen.append((name, owner_id, on))
        return f
    monkeypatch.setattr(crm_weekly, "set_enabled", rec("weekly"))
    monkeypatch.setattr(crm_sales_book, "set_enabled", rec("book"))
    monkeypatch.setattr(crm_aftercare, "set_alert", rec("unhappy"))
    monkeypatch.setattr(crm_mentor, "set_enabled", rec("mentor"))

    async def toggles(pool, uid):
        return {"weekly": False, "unhappy": True, "book": True}
    monkeypatch.setattr(T, "_toggles", toggles)
    for key in ("weekly", "book", "unhappy", "mentor"):
        r = _call(monkeypatch, "POST", "/api/miniapp/crm/tools/toggle", {"key": key, "on": False})
        assert r.status == 200 and _json(r)["toggles"]["weekly"] is False
    assert seen == [("weekly", UID, False), ("book", UID, False), ("unhappy", UID, False),
                    ("mentor", UID, False)]
    for bad in ({"key": "morning", "on": True}, {"key": "weekly", "on": "1"}, {}):
        assert _call(monkeypatch, "POST", "/api/miniapp/crm/tools/toggle", bad).status == 400


def test_weekly_is_the_bot_digest_as_plain_text(monkeypatch):
    from services import crm_weekly

    async def gather(pool, owner_id):
        assert owner_id == UID
        return {"moves": {"won": 2, "won_prev": 1, "won_value": {}}}
    monkeypatch.setattr(crm_weekly, "gather", gather)
    text = _json(_call(monkeypatch, "GET", "/api/miniapp/crm/tools/weekly"))["text"]
    assert "Выиграно: 2" in text and "<" not in text
    monkeypatch.setattr(crm_weekly, "digest_text", lambda d: None)
    assert "нечего" in _json(_call(monkeypatch, "GET", "/api/miniapp/crm/tools/weekly"))["text"]


def test_qr_returns_a_picture_for_each_seller_bot(monkeypatch):
    from services import crm_offline

    async def prepare(pool, owner_id):
        assert owner_id == UID
        return [{"username": "shop_bot", "url": "https://t.me/shop_bot?start=shop"}]
    monkeypatch.setattr(crm_offline, "prepare", prepare)
    d = _json(_call(monkeypatch, "GET", "/api/miniapp/crm/tools/qr"))
    assert d["empty"] is None and d["bots"][0]["png"].startswith("data:image/png;base64,")
    assert "@shop_bot" in d["bots"][0]["caption"]

    async def none(pool, owner_id):
        return []
    monkeypatch.setattr(crm_offline, "prepare", none)
    d = _json(_call(monkeypatch, "GET", "/api/miniapp/crm/tools/qr"))
    assert d["bots"] == [] and "бот-продавец" in d["empty"]


def test_site_publishes_only_on_an_explicit_choice(monkeypatch):
    from services import crm_site
    published = []

    async def gather(pool, owner_id):
        return {"company_name": "Чай", "company_about": "", "city": "", "contact_url": None,
                "bot_id": 1, "products": []}

    async def state(pool, owner_id):
        return ("abc123", bool(published and published[-1]))

    async def set_published(pool, owner_id, on):
        assert owner_id == UID
        published.append(on)
        return "abc123"
    monkeypatch.setattr(crm_site, "gather", gather)
    monkeypatch.setattr(crm_site, "state", state)
    monkeypatch.setattr(crm_site, "set_published", set_published)
    monkeypatch.setattr(T, "site_base", lambda: "https://app.example")
    assert _call(monkeypatch, "POST", "/api/miniapp/crm/tools/site", {}).status == 400
    r = _call(monkeypatch, "POST", "/api/miniapp/crm/tools/site", {"published": True})
    site = _json(r)["site"]
    assert r.status == 200 and published == [True]
    assert site["published"] and site["url"] == "https://app.example/p/abc123"
    assert "<b>" not in site["preview"]
    # Без адреса сервера страницу не открыть — не публикуем молча.
    monkeypatch.setattr(T, "site_base", lambda: "")
    assert _call(monkeypatch, "POST", "/api/miniapp/crm/tools/site", {"published": True}).status == 409
    assert published == [True]


def test_book_needs_a_month_and_says_when_it_is_empty(monkeypatch):
    from services import crm_sales_book as book
    asked = []

    async def orders(pool, owner_id, month):
        asked.append((owner_id, month))
        return []
    monkeypatch.setattr(book, "orders", orders)
    assert _call(monkeypatch, "GET", "/api/miniapp/crm/tools/book.csv", query={"month": "x"}).status == 400
    r = _call(monkeypatch, "GET", "/api/miniapp/crm/tools/book.csv", query={"month": "2026-11"})
    assert r.status == 404 and asked == [(UID, date(2026, 11, 1))]

    async def some(pool, owner_id, month):
        return [{"id": 1}]
    monkeypatch.setattr(book, "orders", some)
    monkeypatch.setattr(book, "to_csv", lambda rows: b"csv")
    r = _call(monkeypatch, "GET", "/api/miniapp/crm/tools/book.csv", query={"month": "2026-11"})
    assert r.status == 200 and r.body == b"csv"
    assert 'filename="sales-2026-11.csv"' in r.headers["Content-Disposition"]


def test_export_is_built_for_the_asking_owner_only(monkeypatch):
    from services import crm_export_all
    who = []

    async def build(pool, owner_id):
        who.append(owner_id)
        return b"PK"
    monkeypatch.setattr(crm_export_all, "build", build)
    r = _call(monkeypatch, "GET", "/api/miniapp/crm/tools/export.zip")
    assert r.status == 200 and r.body == b"PK" and who == [UID]
    assert r.content_type == "application/zip"


def _zero(monkeypatch, payload: bytes, *, uid=UID, ctype=None, name="file"):
    """Ручка загрузки result.json на настоящем aiohttp-сервере (multipart)."""
    from aiohttp import FormData
    from aiohttp.test_utils import TestClient, TestServer
    monkeypatch.setattr(M, "_get_uid", lambda r: uid)

    async def go():
        app = web.Application()
        T.setup_routes(app, object())
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            if ctype:
                r = await client.post("/api/miniapp/crm/tools/zero", data=payload,
                                      headers={"Content-Type": ctype})
            else:
                fd = FormData()
                fd.add_field(name, payload, filename="result.json", content_type="application/json")
                r = await client.post("/api/miniapp/crm/tools/zero", data=fd)
            return r.status, await r.json()
        finally:
            await client.close()
    return asyncio.run(go())


def test_zero_import_parses_and_stores_like_the_bot(monkeypatch):
    from services import crm_zero_launch as Z
    stored = []

    async def store(pool, owner_id, chats):
        stored.append((owner_id, [c["peer"] for c in chats]))
        return len(chats)
    monkeypatch.setattr(Z, "store", store)
    now = int(__import__("time").time())
    export = {"chats": {"list": [{"type": "personal_chat", "id": 501, "name": "Иван", "messages": [
        {"id": 1, "type": "message", "date_unixtime": str(now - 7200), "from_id": "user501",
         "text": "Сколько стоит доставка?"},
        {"id": 2, "type": "message", "date_unixtime": str(now - 7100), "from_id": f"user{UID}",
         "text": "Сейчас посчитаю"},
        {"id": 3, "type": "message", "date_unixtime": str(now - 7000), "from_id": "user501",
         "text": "Жду"}]}]}}
    status, body = _zero(monkeypatch, json.dumps(export).encode("utf-8"))
    assert status == 200, body
    assert stored == [(UID, [501])] and body["report"]["clients"] == 1
    assert "Переписки загружены" in body["text"] and "<b>" not in body["text"]
    # Чужой экспорт — тот же отказ, что в боте, и ничего не пишется.
    alien = json.loads(json.dumps(export))
    alien["chats"]["list"][0]["messages"][1]["from_id"] = "user999"
    status, body = _zero(monkeypatch, json.dumps(alien).encode("utf-8"))
    assert status == 400 and "другого аккаунта" in body["error"] and len(stored) == 1


def test_zero_import_refuses_what_is_not_a_file(monkeypatch):
    status, body = _zero(monkeypatch, b"{not json")
    assert status == 400 and "result.json" in body["error"]
    status, body = _zero(monkeypatch, b"{}", ctype="application/octet-stream")
    assert status == 400 and "Приложите файл" in body["error"]
    status, body = _zero(monkeypatch, b"{}", name="other")
    assert status == 400 and "Приложите файл" in body["error"]
    assert _zero(monkeypatch, b"{}", uid=None)[0] == 401


def test_zero_import_stops_at_the_bots_size_limit(monkeypatch):
    from services import crm_zero_launch as Z
    monkeypatch.setattr(Z, "MAX_BYTES", 1000)
    status, body = _zero(monkeypatch, b" " * 1500)
    assert status == 413 and "20 МБ" in body["error"]


# ── мини-апп ────────────────────────────────────────────────────────────

def test_the_crm_menu_opens_the_tools_module():
    menu = (APP / "screens/crm_clients.js").read_text(encoding="utf-8")
    assert "{value: 'tools', label: '🧰 Сводка, файлы, QR и сайт'}" in menu
    assert "const m = await import(new URL('crm_tools.js', document.baseURI)); v === 'zero' ? m.openZeroImport() : m.openCrmTools();" in menu
    # «Загрузить старые переписки» больше не отсылает в бот: файл выбирают здесь же.
    assert "Пришлите боту result.json" not in menu


def test_the_module_reaches_every_route():
    js = (APP / "crm_tools.js").read_text(encoding="utf-8")
    assert "export async function openCrmTools()" in js
    assert "api('/api/miniapp/crm/tools/zero', {method: 'POST', body: fd" in js
    for tail in ("", "/weekly", "/plan", "/passport", "/passport.csv", "/qr", "/site", "/toggle", "/export.zip",
                 "/book.csv?month="):
        assert "'/api/miniapp/crm/tools" + tail + "'" in js, tail
    assert "['mentor', 'Совет ИИ на неделю в сводке']" in js
    # Публикация сайта — только после явного «да».
    assert "askConfirm('Опубликовать страницу?" in js
    # Тексты сервера — данные: в разметку только через esc().
    assert "innerHTML = text(" in js and "esc(t || '')" in js


# ── живая база ──────────────────────────────────────────────────────────

@pytest.mark.skipif(not DSN, reason="нужна INFRAGRAM_TEST_DSN")
def test_toggles_read_back_what_the_switches_wrote():
    async def go():
        import asyncpg

        from services import (crm_aftercare, crm_morning_plan, crm_sales_book,
                              crm_weekly)
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            await pool.execute("DELETE FROM crm_settings WHERE owner_id = $1", UID)
            await pool.execute("DELETE FROM crm_weekly_digests WHERE owner_id = $1", UID)
            await pool.execute("DELETE FROM crm_morning_plans WHERE owner_id = $1", UID)
            # Новый владелец: всё включено, как у бота по умолчанию.
            on = {"weekly": True, "mentor": True, "unhappy": True, "book": True,
                  "plan": True}
            assert await T._toggles(pool, UID) == on
            await crm_weekly.set_enabled(pool, UID, False)
            await crm_sales_book.set_enabled(pool, UID, False)
            assert await T._toggles(pool, UID) == {**on, "weekly": False, "book": False}
            await crm_aftercare.set_alert(pool, UID, False)
            await crm_weekly.set_enabled(pool, UID, True)
            assert await T._toggles(pool, UID) == {**on, "unhappy": False, "book": False}
            # «Без советов ИИ» — тот же выключатель, что кнопка под сводкой (services/crm_mentor).
            from services import crm_mentor
            await crm_mentor.set_enabled(pool, UID, False)
            assert await T._toggles(pool, UID) == {**on, "mentor": False, "unhappy": False, "book": False}
            assert await crm_mentor.enabled(pool, UID) is False
            # «План на сегодня» — тот же выключатель, что кнопка под утренним
            # сообщением (services/crm_morning_plan).
            await crm_morning_plan.set_enabled(pool, UID, False)
            assert await T._toggles(pool, UID) == {
                **on, "mentor": False, "unhappy": False, "book": False,
                "plan": False}
        finally:
            await pool.execute("DELETE FROM crm_settings WHERE owner_id = $1", UID)
            await pool.execute("DELETE FROM crm_weekly_digests WHERE owner_id = $1", UID)
            await pool.execute("DELETE FROM crm_morning_plans WHERE owner_id = $1", UID)
            await pool.close()
    asyncio.run(go())
