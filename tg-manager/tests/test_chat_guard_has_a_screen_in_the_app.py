"""Охрана чатов настраивается из мини-аппа, а не только из переписки с ботом.

`services/chat_guard` построен целиком: чистка системного шума, приветствие,
антиспам ссылок и пересылок, капча, антифлуд, стоп-слова, ночной режим,
ограничение новичков, предупреждения с наказанием. Всё это было подключено к
ОДНОЙ панели в боте (`/guard`), а в мини-аппе отсутствовало полностью — ни
экрана, ни ручки. Настроить охрану своей группы владелец мог только из
переписки с ботом, а кому выданы предупреждения, не видел нигде: снять варн
можно было лишь командой в ответ на сообщение человека.

Главное, что здесь проверяется, — СКОУП. `chat_guard.get_chat`,
`set_setting`, `toggle_setting` и `reset_warnings` принимают chat_id БЕЗ
владельца: они писались под бота, где чат опознан апдейтом. В мини-аппе
chat_id приходит из адреса, то есть его перебирают, поэтому владелец обязан
проверяться калиткой с ранним возвратом ДО любого вызова движка.
"""
from __future__ import annotations

import json
import re

import pytest

from tests.miniapp_source import api_function, api_routes, js_function, miniapp_everything

ROUTES = ("/api/miniapp/guard/chats",
          "/api/miniapp/guard/chat/{chat_id}/setting",
          "/api/miniapp/guard/chat/{chat_id}/warnings",
          "/api/miniapp/guard/chat/{chat_id}/warnings/reset")


def test_all_four_routes_exist():
    have = api_routes()
    for path in ROUTES:
        assert path in have, f"нет ручки {path}"


@pytest.mark.parametrize("fn", ["guard_chat_setting", "guard_warnings",
                                "guard_warnings_reset"])
def test_every_chat_id_from_the_url_passes_the_owner_gate(fn):
    body = api_function(fn)
    assert "_own_guard_chat(chat_id, uid)" in body, \
        f"{fn}: чат из адреса не проверяется на владельца"
    gate = body.index("_own_guard_chat(chat_id, uid)")
    tail = body[gate:gate + 200]
    assert "return _err(" in tail, \
        f"{fn}: калитка без РАННЕГО возврата — проверка ничего не держит"
    # Движок зовётся только после калитки.
    for engine in ("set_setting", "toggle_setting", "reset_warnings",
                   "list_warnings"):
        pos = body.find("chat_guard." + engine)
        if pos >= 0:
            assert pos > gate, f"{fn}: {engine} зовётся до проверки владельца"


def test_the_gate_asks_the_base_for_the_owner():
    src = api_function("_own_guard_chat")
    assert "WHERE chat_id=$1 AND owner_id=$2" in src, \
        "калитка не держит владельца в самом запросе"


@pytest.fixture
def ep(monkeypatch):
    from unittest.mock import AsyncMock

    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request
    from services import mini_app_api, mini_app_bots

    pool = AsyncMock()
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda request: 42)
    monkeypatch.setattr(mini_app_api, "_safe_fetchrow",
                        AsyncMock(return_value={"chat_id": -100500, "title": "Чат",
                                                "username": "", "is_active": True,
                                                "settings": {}}))
    app = web.Application()
    mini_app_bots.setup_routes(app, pool)
    routes = {r.resource.canonical: r for r in app.router.routes()}

    async def _call(path, body=None, method="POST", chat="-100500"):
        canonical = path.replace("{chat_id}", "{chat_id}")
        route = routes[canonical]
        req = make_mocked_request(method, canonical.replace("{chat_id}", chat),
                                  match_info={"chat_id": chat})
        req.json = AsyncMock(return_value=body if body is not None else {})
        resp = await route.handler(req)
        return resp, json.loads(resp.text)

    return _call


@pytest.mark.asyncio
async def test_a_foreign_chat_is_refused_before_the_engine(monkeypatch):
    from unittest.mock import AsyncMock

    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request
    from services import chat_guard, mini_app_api, mini_app_bots

    setter = AsyncMock(return_value={})
    monkeypatch.setattr(chat_guard, "set_setting", setter)
    monkeypatch.setattr(chat_guard, "toggle_setting", setter)
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda request: 42)
    # Чужой чат — калитка не нашла строки.
    monkeypatch.setattr(mini_app_api, "_safe_fetchrow", AsyncMock(return_value=None))
    app = web.Application()
    mini_app_bots.setup_routes(app, AsyncMock())
    route = next(r for r in app.router.routes()
                 if r.resource.canonical == "/api/miniapp/guard/chat/{chat_id}/setting")
    req = make_mocked_request("POST", "/api/miniapp/guard/chat/-1/setting",
                              match_info={"chat_id": "-100777"})
    req.json = AsyncMock(return_value={"key": "captcha"})
    resp = await route.handler(req)
    assert resp.status == 404
    setter.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_unknown_setting_is_refused(ep, monkeypatch):
    from unittest.mock import AsyncMock

    from services import chat_guard

    setter = AsyncMock(return_value={})
    monkeypatch.setattr(chat_guard, "set_setting", setter)
    resp, data = await ep("/api/miniapp/guard/chat/{chat_id}/setting",
                          {"key": "drop_table"})
    assert resp.status == 400
    assert re.search(r"[а-яА-Я]", data["error"]), data
    setter.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("key,value", [("flood_count", 1), ("flood_count", 10 ** 9),
                                       ("max_warns", 0), ("night_from", 24),
                                       ("mute_minutes", -5)])
async def test_a_number_outside_its_range_is_refused(ep, monkeypatch, key, value):
    from unittest.mock import AsyncMock

    from services import chat_guard

    setter = AsyncMock(return_value={})
    monkeypatch.setattr(chat_guard, "set_setting", setter)
    resp, _ = await ep("/api/miniapp/guard/chat/{chat_id}/setting",
                       {"key": key, "value": value})
    # «Порог флуда 1» и «мьют на миллиард минут» — это не настройка, а
    # выключенная защита с виду включённой.
    assert resp.status == 400, f"{key}={value} приняли"
    setter.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_unknown_punishment_is_refused(ep, monkeypatch):
    from unittest.mock import AsyncMock

    from services import chat_guard

    setter = AsyncMock(return_value={})
    monkeypatch.setattr(chat_guard, "set_setting", setter)
    resp, _ = await ep("/api/miniapp/guard/chat/{chat_id}/setting",
                       {"key": "warn_action", "value": "shoot"})
    assert resp.status == 400
    setter.assert_not_awaited()


@pytest.mark.asyncio
async def test_stopwords_are_lowercased_deduped_and_trimmed(ep, monkeypatch):
    from unittest.mock import AsyncMock

    from services import chat_guard

    setter = AsyncMock(return_value={"stopwords": ["спам"]})
    monkeypatch.setattr(chat_guard, "set_setting", setter)
    resp, _ = await ep("/api/miniapp/guard/chat/{chat_id}/setting",
                       {"key": "stopwords", "value": " СПАМ \nспам\n\nкупи "})
    assert resp.status == 200
    # Движок ищет в НИЖНЕМ регистре (`find_stopword`): «СПАМ» из панели иначе
    # не сработал бы ни разу, а пустые строки раздували список молча.
    assert setter.await_args.args[3] == ["спам", "купи"], setter.await_args


@pytest.mark.asyncio
async def test_a_toggle_without_a_value_flips_the_switch(ep, monkeypatch):
    from unittest.mock import AsyncMock

    from services import chat_guard

    flip = AsyncMock(return_value={"captcha": True})
    monkeypatch.setattr(chat_guard, "toggle_setting", flip)
    resp, data = await ep("/api/miniapp/guard/chat/{chat_id}/setting",
                          {"key": "captcha"})
    assert resp.status == 200 and data["settings"]["captcha"] is True
    assert flip.await_args.args[2] == "captcha"


@pytest.mark.asyncio
async def test_clearing_warnings_of_a_clean_member_is_not_called_done(ep, monkeypatch):
    from unittest.mock import AsyncMock

    from services import chat_guard

    reset = AsyncMock()
    monkeypatch.setattr(chat_guard, "get_warnings", AsyncMock(return_value=0))
    monkeypatch.setattr(chat_guard, "reset_warnings", reset)
    resp, data = await ep("/api/miniapp/guard/chat/{chat_id}/warnings/reset",
                          {"user_id": 7})
    assert resp.status == 404, data
    reset.assert_not_awaited()


@pytest.mark.asyncio
async def test_clearing_warnings_says_how_many_were_cleared(ep, monkeypatch):
    from unittest.mock import AsyncMock

    from services import chat_guard

    monkeypatch.setattr(chat_guard, "get_warnings", AsyncMock(return_value=3))
    monkeypatch.setattr(chat_guard, "reset_warnings", AsyncMock())
    resp, data = await ep("/api/miniapp/guard/chat/{chat_id}/warnings/reset",
                          {"user_id": 7})
    assert resp.status == 200 and data["cleared"] == 3
    assert "3" in data["message"], data["message"]


def test_the_warnings_list_is_paged_and_says_how_many_there_are():
    body = api_function("guard_warnings")
    assert "_list_limit(" in body and "_list_offset(" in body, \
        "список предупреждений без потолка и сдвига"
    assert "count_warnings" in body and '"total"' in body, \
        "список не говорит, сколько всего предупреждённых"


def test_the_engine_got_a_shared_door_for_the_whole_list():
    import inspect

    from services import chat_guard

    src = inspect.getsource(chat_guard.list_warnings)
    assert "LIMIT $2 OFFSET $3" in src, "страницы у списка предупреждений нет"
    assert "warns > 0" in src, "в список попадут погашенные предупреждения"


def test_the_screen_exists_and_is_reachable():
    src = miniapp_everything()
    assert 'onclick="openChatGuard()"' in src, "плитки «Охрана чатов» нет"
    assert 'id="s-chatguard"' in src, "экрана охраны чатов нет"
    for fn in ("openChatGuard", "loadChatGuard", "guardToggle", "guardSetNum",
               "guardSetStopwords", "guardWarnings", "guardResetWarns"):
        assert re.search(r"function\s+" + fn + r"\s*\(", src), f"нет функции {fn}"


def test_the_tile_is_on_the_section_map():
    from services.task_sections import section_of_tile

    sec = section_of_tile("Охрана чатов")
    assert sec is not None and sec.key == "channels", \
        "плитка охраны чатов не на карте разделов — в боте этого раздела нет"


def test_the_screen_never_prints_setting_keys_to_the_owner():
    src = miniapp_everything()
    i = src.index("GRD_LABELS")
    labels = src[i:i + 1600]
    # Каждая настройка, которую экран показывает, обязана иметь русскую
    # подпись: 'antiflood' и 'warn_action' на экране — то же, что имя столбца.
    for key in ("antiflood", "warn_action", "night_mode", "stopwords_action",
                "newbie_restrict", "captcha_timeout"):
        assert key + ":" in labels, f"у настройки {key} нет русской подписи"


def test_the_screen_trusts_the_server_with_the_saved_settings():
    body = js_function("_guardSave")
    assert "d.settings" in body, \
        "экран правит настройку у себя — показывал бы то, чего в базе может не быть"
    assert "/setting" in body
