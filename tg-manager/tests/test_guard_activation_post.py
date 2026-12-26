"""Пост «Модератор активирован»: формат публикаций ИИ + кнопки быстрых действий.

Владелец (26.12.2026): вместо примитивного текста со списком команд бот, ставший
админом группы, должен прислать оформленную публикацию — в том же формате, в
котором пишет наш ИИ, — с кнопками, которые сразу применяют настройку в чате.

Здесь — чистая часть (services/guard_welcome + community_post_format), без
aiogram и Telegram: какой пост собирается, какие кнопки в нём, как идёт
запасной вид и перерисовка.
"""
from __future__ import annotations

import asyncio

from services import chat_guard as cg
from services import community_post_format as pf
from services import guard_welcome as gw
from services.community_builder import TgError

CHAT = -1001234567890


def _pack(action: str, key: str) -> str:
    # Формат GuardCb.pack(): prefix:action:chat_id:key.
    return f"guard:{action}:{CHAT}:{key}"


def _post(settings=None, missing=(), title="Мой чат", url=""):
    s = dict(cg.DEFAULT_SETTINGS)
    s.update(settings or {})
    return gw.build_post(title, s, list(missing), pack=_pack, rights_url=url)


def _attempts(post):
    return {kind: (method, params) for method, kind, params in pf.attempts_for(post, "rich")}


def test_post_is_a_rich_publication_like_the_ai_posts():
    a = _attempts(_post())
    method, params = a["rich"]
    assert method == "sendRichMessage"
    h = params["rich_message"]["html"]
    assert h.startswith("<h1>🛡 Модератор активирован</h1>")
    assert "<h3>Уже работает</h3>" in h and "<ul>" in h and "<aside>" in h and "<footer>" in h
    # Тот же форматтер, что у публикаций ИИ: запасные виды — HTML и простой текст.
    assert a["html"][0] == "sendMessage" and a["html"][1]["parse_mode"] == "HTML"
    assert a["plain"][0] == "sendMessage"


def test_every_quick_action_is_a_button_inside_the_post():
    h = _attempts(_post())["rich"][1]["rich_message"]["html"]
    for key in gw.TOGGLES:
        assert 'type="callback_data"' in h
        assert f'data="guard:wset:{CHAT}:{key}"' in h, key
    assert f'data="guard:wpanel:{CHAT}:"' in h
    # Без нехватки прав кнопок про права нет.
    assert "wrights" not in h and "Выдать права" not in h


def test_buttons_survive_in_both_fallbacks():
    a = _attempts(_post())
    for kind in ("html", "plain"):
        kb = a[kind][1]["reply_markup"]["inline_keyboard"]
        datas = [b.get("callback_data") for row in kb for b in row]
        for key in gw.TOGGLES:
            assert f"guard:wset:{CHAT}:{key}" in datas, (kind, key)
        assert all(len(d.encode()) <= 64 for d in datas if d)


def test_enabled_settings_are_marked_and_green():
    h = _attempts(_post({"captcha": True}))["rich"][1]["rich_message"]["html"]
    assert (f'<tg-button type="callback_data" style="success" data="guard:wset:{CHAT}:captcha">'
            "✅ Капча</tg-button>") in h
    assert f'data="guard:wset:{CHAT}:antiflood">🌊 Антифлуд</tg-button>' in h
    kb = _attempts(_post({"captcha": True}))["html"][1]["reply_markup"]["inline_keyboard"]
    labels = {b["callback_data"]: b["text"] for row in kb for b in row if "callback_data" in b}
    assert labels[f"guard:wset:{CHAT}:captcha"] == "✅ Капча"


def test_chat_title_is_data_not_markup():
    h = _attempts(_post(title="**Барахолка** <b>x</b>"))["rich"][1]["rich_message"]["html"]
    assert "«**Барахолка** &lt;b&gt;x&lt;/b&gt;»" in h


def test_missing_rights_warn_and_offer_a_fix():
    url = "https://t.me/guardbot?startgroup=guard&admin=delete_messages+restrict_members"
    h = _attempts(_post(missing=["удаление сообщений"], url=url))["rich"][1]["rich_message"]["html"]
    assert "Не хватает прав:</b> удаление сообщений" in h
    assert '<tg-button type="url" style="danger"' in h and "Выдать права" in h
    assert f'data="guard:wrights:{CHAT}:"' in h


def test_existing_publications_are_unchanged_by_actions():
    """Посты без кнопок действий (публикации сообществ) — как раньше."""
    attempts = pf.build_attempts("Заголовок", "Текст\n\n[[Канал|https://t.me/x]]")
    plain = attempts[-1][2]
    assert "reply_markup" not in plain
    assert attempts[1][2]["reply_markup"] == {"inline_keyboard": [[{"text": "Канал", "url": "https://t.me/x"}]]}
    assert "callback_data" not in attempts[0][2]["rich_message"]["html"]


def test_oversized_callback_is_dropped_not_sent():
    post = pf.Post(title="T", blocks=[], buttons=[], actions=[[pf.Action("ok", data="x" * 64),
                                                              pf.Action("big", data="x" * 65)]])
    kb = pf.attempts_for(post, "html")[0][2]["reply_markup"]["inline_keyboard"]
    assert [b["text"] for b in kb[0]] == ["ok"]


class _Tg:
    def __init__(self, refuse=()):
        self.calls = []
        self._refuse = dict(refuse)

    async def call(self, method, **params):
        self.calls.append((method, params))
        kind = "rich" if "rich_message" in params else ("html" if params.get("parse_mode") else "plain")
        err = self._refuse.get(kind)
        if err:
            raise err
        return {"message_id": 7}


def test_send_falls_back_only_after_an_explicit_refusal():
    tg = _Tg(refuse={"rich": TgError("Bad Request: can't parse", 400)})
    msg, kind = asyncio.run(gw.send(tg, CHAT, _post()))
    assert kind == "html" and msg == {"message_id": 7}
    assert [m for m, _ in tg.calls] == ["sendRichMessage", "sendMessage"]
    assert all(p["chat_id"] == CHAT for _, p in tg.calls)


def test_send_never_posts_twice_after_a_network_failure():
    tg = _Tg(refuse={"rich": TgError("Неизвестен итог отправки Telegram", outcome_unknown=True)})
    try:
        asyncio.run(gw.send(tg, CHAT, _post()))
    except TgError:
        pass
    else:
        raise AssertionError("сетевой сбой должен подняться, а не уйти вторым видом")
    assert len(tg.calls) == 1


def test_edit_redraws_in_place_and_not_modified_is_success():
    tg = _Tg(refuse={"rich": TgError("Bad Request: message is not modified", 400)})
    assert asyncio.run(gw.edit(tg, CHAT, 55, _post(), rich=True)) == "rich"
    method, params = tg.calls[0]
    assert method == "editMessageText" and params["message_id"] == 55 and "rich_message" in params
    tg2 = _Tg()
    assert asyncio.run(gw.edit(tg2, CHAT, 55, _post(), rich=False)) == "html"
    assert "rich_message" not in tg2.calls[0][1] and tg2.calls[0][1]["reply_markup"]


def test_rights_and_toasts():
    from types import SimpleNamespace as NS
    assert gw.missing_rights(NS(status="administrator", can_delete_messages=True,
                                can_restrict_members=False)) == ["блокировка пользователей"]
    assert gw.missing_rights(NS(status="creator")) == []
    assert gw.toggle_toast("antiflood", False, []) == "Антифлуд: выключено"
    assert "блокировка пользователей" in gw.toggle_toast("captcha", True, ["блокировка пользователей"])
    assert "блокировка" not in gw.toggle_toast("clean_service", True, ["блокировка пользователей"])


class _Pool:
    """Хранилище guard_chats в памяти: только запросы chat_guard.get_chat/set/toggle."""

    def __init__(self, settings=None):
        import json
        self.settings = json.dumps(settings or {})

    async def fetchrow(self, q, *a):
        return {"id": 1, "owner_id": 5, "chat_id": a[0], "title": "", "username": "",
                "is_active": True, "settings": self.settings}

    async def execute(self, q, chat_id, settings_json):
        self.settings = settings_json


def test_welcome_toggle_keeps_the_owners_own_text():
    pool = _Pool({"welcome_text": "Привет, {name}! Правила в закрепе."})
    s, on = asyncio.run(gw.apply_toggle(pool, CHAT, "welcome"))
    assert on is False and s["welcome_text"] is None
    assert s["welcome_saved"] == "Привет, {name}! Правила в закрепе."
    s, on = asyncio.run(gw.apply_toggle(pool, CHAT, "welcome"))
    assert on is True and s["welcome_text"] == "Привет, {name}! Правила в закрепе."


def test_welcome_toggle_turns_on_a_default_greeting():
    s, on = asyncio.run(gw.apply_toggle(_Pool(), CHAT, "welcome"))
    assert on is True and s["welcome_text"] == gw.DEFAULT_WELCOME


def test_toggle_saves_setting_and_rejects_unknown_keys():
    pool = _Pool()
    s, on = asyncio.run(gw.apply_toggle(pool, CHAT, "captcha"))
    assert on is True and cg.merge_settings(pool.settings)["captcha"] is True
    try:
        asyncio.run(gw.apply_toggle(pool, CHAT, "max_warns"))
    except ValueError:
        pass
    else:
        raise AssertionError("ключ вне поста не переключается")
