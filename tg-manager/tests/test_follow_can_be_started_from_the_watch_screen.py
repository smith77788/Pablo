"""Наблюдение ставится прямо с экрана «Наблюдение» и командой /follow.

Скриншот владельца 29.12.2026: экран «Наблюдение» показывал «Изменений 0 ·
Под наблюдением 0», и создать наблюдение отсюда было нельзя: только кнопка
«История проверок» даты регистрации, а там «Следить» в строке уже
проверенного объекта. В боте то же самое: только кнопка «📌 Следить» в
карточке разбора.

Теперь:
  * на экране есть «＋ Поставить под наблюдение» с вводом @username или ссылки;
  * объект, который уже проверяли, ставится сразу;
  * незнакомый уходит на проверку даты регистрации, и она сама ставит его
    под наблюдение, когда узнаёт номер объекта.
"""
from __future__ import annotations

import asyncio
import pytest

from services import mini_app_entity_follows as EF
from services import operation_bus
from tests.miniapp_source import js_function
from tests.test_entity_follows_in_the_app import UID, _call


def test_an_unknown_username_goes_to_a_check_that_follows_it(monkeypatch):
    submitted = []

    async def _submit(pool, uid, op_type, params, **kw):
        submitted.append((uid, op_type, params))
        return 4242

    monkeypatch.setattr(operation_bus, "submit", _submit)
    st, d, writes, _ = _call(monkeypatch, "POST", "/api/miniapp/follows",
                             {"target": "https://t.me/Rivals_Chan", "check": True})
    assert st == 200 and d["pending"] is True and d["op_id"] == 4242
    assert submitted == [(UID, "reg_check",
                          {"target": "@rivals_chan", "follow": True, "follow_label": None})]
    assert writes == [], "номер объекта ещё неизвестен — ставит сама проверка"


def test_a_known_object_is_followed_at_once_even_with_check(monkeypatch):
    async def _submit(*a, **k):
        pytest.fail("уже проверенный объект на проверку не отправляется")

    monkeypatch.setattr(operation_bus, "submit", _submit)
    known = {"entity_id": 777, "entity_type": "channel", "username": "news", "display_name": "N"}
    st, d, writes, _ = _call(monkeypatch, "POST", "/api/miniapp/follows",
                             {"target": "@news", "check": True}, known=known)
    assert st == 200 and d["added"] and not d.get("pending")
    assert writes == [("follow", UID, 777, "channel", None)]


def test_an_unknown_number_is_not_guessed(monkeypatch):
    st, d, writes, _ = _call(monkeypatch, "POST", "/api/miniapp/follows",
                             {"target": 12345, "check": True})
    assert st == 404 and "@username" in d["error"] and not writes


def test_the_check_puts_the_object_under_watch(monkeypatch):
    from services import op_worker  # noqa: F401  (подставляет _w в драйверы)
    from services import registration_checker as rc
    from services.op_drivers import intel

    async def _info(pool, owner_id, target):
        assert target == "@rivals_chan"
        return {"entity_id": 9001, "entity_type": "channel", "title": "Соперник",
                "username": "rivals_chan", "method": "id_interpolation"}

    async def _cache(*a, **k):
        return None

    followed = []

    async def _follow(pool, owner_id, entity_id, entity_type, label):
        followed.append((owner_id, entity_id, entity_type, label))
        return True

    monkeypatch.setattr(rc, "get_entity_full_info", _info)
    monkeypatch.setattr(rc, "cache_result", _cache)
    monkeypatch.setattr(EF, "follow_known", _follow)
    res = asyncio.run(intel._exec_reg_check(
        None, None, 1, UID, {"target": "@rivals_chan", "follow": True, "follow_label": None}))
    assert res["status"] == "done" and res["followed"] is True
    assert followed == [(UID, 9001, "channel", None)]
    assert "под наблюдение" in res["summary"]


def test_an_ordinary_check_does_not_follow(monkeypatch):
    from services import op_worker  # noqa: F401
    from services import registration_checker as rc
    from services.op_drivers import intel

    async def _info(pool, owner_id, target):
        return {"entity_id": 9001, "entity_type": "channel", "title": "Соперник",
                "username": "rivals_chan"}

    async def _cache(*a, **k):
        return None

    monkeypatch.setattr(rc, "get_entity_full_info", _info)
    monkeypatch.setattr(rc, "cache_result", _cache)
    monkeypatch.setattr(EF, "follow_known", lambda *a, **k: pytest.fail("не просили следить"))
    res = asyncio.run(intel._exec_reg_check(None, None, 1, UID, {"target": "@rivals_chan"}))
    assert res["status"] == "done" and "followed" not in res


def test_the_watch_screen_has_its_own_add_button():
    render = js_function("fwRender")
    assert "fwAddPrompt()" in render and "Поставить под наблюдение" in render
    add = js_function("fwAddPrompt")
    assert "askPrompt(" in add and "check: true" in add and "/api/miniapp/follows" in add
    assert "r.pending" in add, "экран не говорит, что объект ушёл на проверку"
    assert "openRegCheck" not in js_function("fwChangesHtml"), (
        "пустой экран снова отправляет в историю проверок вместо кнопки здесь")
