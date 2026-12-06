"""Метрики и состав экосистемы пересчитываются из мини-аппа, а не только из бота.

`ecosystem_brain.sync_ecosystem_scores` и `sync_ecosystem_members` звал один
вход — экран экосистем в боте. При этом карточка экосистемы в мини-аппе
ПОКАЗЫВАЛА ровно те числа, которые они обновляют (health / pressure / risk из
строки `ecosystems`): пересчитать их было нечем, то есть числа старели до того
дня, когда владелец зайдёт в бота, а карточка уверенно показывала здоровье
экосистемы, половина аккаунтов которой уже забанена.

Отдельно здесь проверяется подпись прокси в отчёте сверки: колонка
`user_proxies.proxy_url` хранится ЗАШИФРОВАННОЙ, и движок брал её прямо из
базы — в отчёте стоял кусок шифротекста, по которому свой прокси не узнать, а
расшифрованный адрес нёс бы логин с паролем. Подпись идёт через общую дверь
показа прокси.
"""
from __future__ import annotations

import json
import re

import pytest

from tests.miniapp_source import api_function, api_routes, js_function, miniapp_everything


def test_the_route_exists():
    assert "/api/miniapp/ecosystem/{eco_id}/resync" in api_routes(), \
        "ручки пересчёта экосистемы нет"


def test_the_handler_is_scoped_and_leans_on_the_engine():
    body = api_function("ecosystem_resync")
    assert "_get_uid(request)" in body and '"Unauthorized", 401' in body
    assert "FROM ecosystems WHERE id=$1 AND owner_id=$2" in body, \
        "чужую экосистему пересчитает любой, кто подберёт id"
    for fn in ("sync_ecosystem_scores", "sync_ecosystem_members"):
        assert fn in body, f"ручка не зовёт {fn}"
    assert "UPDATE ecosystems" not in body and "DELETE FROM" not in body, \
        "ручка пишет свой пересчёт вместо движка"


def _make_post(monkeypatch, owns: int = 1):
    """Стенд ручки. `_safe_count` подменяется ДО регистрации маршрутов: замыкание
    `setup_routes` берёт общие двери ПО ЗНАЧЕНИЮ, и патч после регистрации
    ручка уже не увидит — тест про чужую экосистему так был бы вечно зелёным.
    """
    from unittest.mock import AsyncMock

    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request
    from services import mini_app_api, mini_app_networks

    pool = AsyncMock()
    monkeypatch.setattr(mini_app_api, "_get_uid", lambda request: 42)
    monkeypatch.setattr(mini_app_api, "_safe_count", AsyncMock(return_value=owns))
    app = web.Application()
    mini_app_networks.setup_routes(app, pool)
    route = next(r for r in app.router.routes()
                 if r.resource.canonical == "/api/miniapp/ecosystem/{eco_id}/resync")

    async def _post(body, eco="7"):
        req = make_mocked_request("POST", "/api/miniapp/ecosystem/%s/resync" % eco,
                                  match_info={"eco_id": eco})
        req.json = AsyncMock(return_value=body)
        resp = await route.handler(req)
        return resp, json.loads(resp.text)

    return _post


@pytest.fixture
def post(monkeypatch):
    return _make_post(monkeypatch)


@pytest.mark.asyncio
async def test_an_unknown_mode_is_refused_and_nothing_is_recounted(post, monkeypatch):
    from unittest.mock import AsyncMock

    from services import ecosystem_brain

    scores = AsyncMock(return_value={})
    members = AsyncMock(return_value={})
    monkeypatch.setattr(ecosystem_brain, "sync_ecosystem_scores", scores)
    monkeypatch.setattr(ecosystem_brain, "sync_ecosystem_members", members)
    resp, data = await post({"mode": "vsyo"})
    assert resp.status == 400
    assert re.search(r"[а-яА-Я]", data["error"]), data
    scores.assert_not_awaited()
    members.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_foreign_ecosystem_is_not_recounted(monkeypatch):
    from unittest.mock import AsyncMock

    from services import ecosystem_brain

    scores = AsyncMock(return_value={})
    monkeypatch.setattr(ecosystem_brain, "sync_ecosystem_scores", scores)
    post = _make_post(monkeypatch, owns=0)
    resp, _ = await post({"mode": "scores"})
    assert resp.status == 404
    scores.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_scores_answer_names_the_numbers_it_wrote(post, monkeypatch):
    from unittest.mock import AsyncMock

    from services import ecosystem_brain

    monkeypatch.setattr(ecosystem_brain, "sync_ecosystem_scores", AsyncMock(
        return_value={"health": 0.42, "pressure": 3, "risk_level": "средний",
                      "stability": 0.5, "reliability": 0.6}))
    resp, data = await post({"mode": "scores"})
    assert resp.status == 200, data
    assert data["health"] == 0.42 and data["risk_level"] == "средний"
    assert "42%" in data["message"] and "средний" in data["message"], data["message"]


@pytest.mark.asyncio
async def test_the_member_report_speaks_russian_about_types(post, monkeypatch):
    from unittest.mock import AsyncMock

    from services import ecosystem_brain

    monkeypatch.setattr(ecosystem_brain, "sync_ecosystem_members", AsyncMock(
        return_value={"ok": 4, "removed": 2, "stale": [
            {"type": "account", "id": 1, "label": "Иван", "issue": "заблокирован"},
            {"type": "proxy", "id": 2, "label": "дом", "issue": "прокси неактивен"}]}))
    resp, data = await post({"mode": "members"})
    assert resp.status == 200, data
    assert [m["type_ru"] for m in data["stale"]] == ["аккаунт", "прокси"], \
        "экран получит имена типов как в коде ('account'), а не по-русски"
    assert data["ok_count"] == 4 and data["removed"] == 2
    for part in ("4", "2"):
        assert part in data["message"], data["message"]


@pytest.mark.asyncio
async def test_a_broken_recount_is_not_reported_as_done(post, monkeypatch):
    from unittest.mock import AsyncMock

    from services import ecosystem_brain

    monkeypatch.setattr(ecosystem_brain, "sync_ecosystem_scores",
                        AsyncMock(side_effect=RuntimeError("БД упала")))
    resp, _ = await post({"mode": "scores"})
    assert resp.status == 500


def test_the_proxy_in_the_report_is_not_ciphertext_and_not_a_password():
    from services import ecosystem_brain

    label = ecosystem_brain._proxy_label
    # Свой ярлык — как есть.
    assert label({"proxy_url": "ENC:abc", "label": "дом"}, 5) == "дом"
    # Без ярлыка — адрес БЕЗ логина и пароля.
    shown = label({"proxy_url": "socks5://user:secret@1.2.3.4:1080", "label": None}, 5)
    assert "secret" not in shown and "user" not in shown, \
        f"в отчёт ушли креды прокси: {shown}"
    assert "1.2.3.4" in shown, shown
    # Пустая колонка — узнаваемая подпись, а не пустое место.
    assert label({"proxy_url": None, "label": None}, 5) == "proxy#5"


def test_the_engine_asks_the_base_for_the_proxy_label():
    import inspect

    from services import ecosystem_brain

    src = inspect.getsource(ecosystem_brain.sync_ecosystem_members)
    assert "_proxy_label(row" in src, \
        "подпись прокси снова берётся из колонки напрямую"
    prefetch = inspect.getsource(ecosystem_brain)
    assert "is_alive, proxy_url, label FROM user_proxies" in prefetch, \
        "ярлык прокси не выбирается — подписью станет шифротекст"


def test_the_ecosystem_card_has_both_doors():
    src = miniapp_everything()
    for call in ("ecoResync('scores')", "ecoResync('members')"):
        assert call in src, f"в карточке экосистемы нет кнопки {call}"
    assert re.search(r"function\s+ecoResync\s*\(", src), "нет функции ecoResync"
    assert 'id="ecoResyncBox"' in src, "отчёту сверки некуда вставиться"


def test_the_button_confirms_the_member_sync_and_reloads_the_card():
    body = js_function("ecoResync")
    assert "/resync" in body, "кнопка зовёт не ту ручку"
    assert "askConfirm" in body and "members" in body, \
        "сверка состава идёт без подтверждения"
    assert "d.message" in body, "экран печатает свой текст вместо серверного"
    assert "openEcoDetail(CUR_ECO_ID)" in body, \
        "после пересчёта карточка показывает прежние числа"
