"""Разбор канала по @имени: чтение открытой страницы, выводы, посты, вход бота."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from bot.handlers import channel_checkup as door
from services import channel_admin as ca
from services import channel_checkup as cc

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)


def _msg(pid, when, text, views="1.2K", reply=""):
    quote = (f'<a class="tgme_widget_message_reply"><div class="tgme_widget_message_text js-message_reply_text">'
             f'{reply}</div></a>') if reply else ""
    return (f'<div class="tgme_widget_message_wrap js-widget_message_wrap"><div class="tgme_widget_message" '
            f'data-post="shop/{pid}">{quote}<div class="tgme_widget_message_text js-message_text" dir="auto">'
            f'{text}</div><span class="tgme_widget_message_views">{views}</span>'
            f'<a class="tgme_widget_message_date"><time datetime="{when.isoformat()}">12:00</time></a></div></div>')


def _page(*msgs, about="Мебель на заказ"):
    return ('<div class="tgme_channel_info"><div class="tgme_channel_info_header_title"><span dir="auto">'
            'Мебель &amp; уют</span></div><div class="tgme_channel_info_counters">'
            '<div class="tgme_channel_info_counter"><span class="counter_value">12.5K</span> '
            '<span class="counter_type">subscribers</span></div></div>'
            f'<div class="tgme_channel_info_description">{about}</div></div>' + "".join(msgs))


def _posts(n, *, start=NOW - timedelta(days=2), step=timedelta(days=1), views=lambda i: 1000,
           text=lambda i: f"Как выбрать стол номер {i}, чтобы он прослужил долго?"):
    return [{"id": 500 - i, "date": start - step * i, "views": views(i), "text": text(i)}
            for i in range(n)]


def _snap(posts, about="Мебель на заказ, пишите @shop_boss"):
    return {"title": "Мебель", "about": about, "username": "shop", "members_count": 12500,
            "recent": posts}


@pytest.mark.parametrize("raw,value", [
    ("1.2K", 1200), ("3,4M", 3_400_000), ("12 345", 12345), ("987", 987), ("", 0), ("нет", 0)])
def test_counters_are_read_as_numbers(raw, value):
    assert cc.number(raw) == value


def test_page_becomes_a_snapshot():
    d = cc.parse_page(_page(
        _msg(7, NOW, "Привет,<br/>это <b>стол</b> &amp; стул", reply="чужая цитата"),
        _msg(8, NOW, "Цитата: <div>внутри</div> и хвост", views="987")))
    assert (d["title"], d["about"], d["members_count"]) == ("Мебель & уют", "Мебель на заказ", 12500)
    first, second = d["recent"]
    assert first["text"] == "Привет,\nэто стол & стул"      # своё, а не цитата ответа
    assert (first["id"], first["views"], first["date"]) == (7, 1200, NOW)
    assert second["text"] == "Цитата: внутри и хвост"


def _read(monkeypatch, pages):
    from services import sales_source
    asked = []

    async def fetch(url):
        asked.append(url)
        page = pages[len(asked) - 1]
        if isinstance(page, Exception):
            raise page
        return page

    monkeypatch.setattr(sales_source, "fetch_html", fetch)
    return asked, lambda: asyncio.run(cc.read("shop"))


def test_reading_goes_back_in_history_and_survives_a_broken_page(monkeypatch):
    from services.sales_source import SourceError
    asked, run = _read(monkeypatch, [_page(_msg(30, NOW, "новый"), _msg(29, NOW, "старый")),
                                     SourceError("сбой")])
    snap = run()
    assert [p["id"] for p in snap["recent"]] == [30, 29]
    assert asked == ["https://t.me/s/shop", "https://t.me/s/shop?before=29"]


def test_missing_or_empty_channel_is_explained(monkeypatch):
    _, run = _read(monkeypatch, ["<html>страница человека</html>"])
    with pytest.raises(cc.CheckupError, match="Открытого канала"):
        run()
    _, run = _read(monkeypatch, [_page(_msg(1, NOW, ""))])
    with pytest.raises(cc.CheckupError, match="нет постов"):
        run()


def test_healthy_channel_gets_no_invented_problems():
    r = cc.analyze(_snap(_posts(20)), now=NOW)
    assert not any("Просмотры" in x or "молчит" in x or "описани" in x for x in r["fix"])
    assert "Посты выходят регулярно, без долгих пауз." in r["good"]


def test_problems_visible_in_data_are_named():
    posts = _posts(20, start=NOW - timedelta(days=9), views=lambda i: 300 if i < 10 else 1000,
                   text=lambda i: f"Новинка {i} в салоне. https://shop.ru/{i}")
    text = " ".join(cc.analyze(_snap(posts, about=""), now=NOW)["fix"])
    assert "Канал молчит 9 дней" in text
    assert "раньше пост обычно собирал 1 000, сейчас 300" in text.replace("\u00a0", " ")
    assert "нет описания" in text


def test_best_hour_is_advised_only_when_the_data_shows_it():
    posts = []
    for i in range(24):
        evening = i % 6 == 0
        at = (NOW - timedelta(days=2 + i)).replace(hour=16 if evening else 7)
        posts.append({"id": 500 - i, "date": at, "views": 2000 if evening else 1000,
                      "text": f"Совет {i}: как ухаживать за столом?"})
    r = cc.analyze(_snap(posts), now=NOW)
    assert r["best_hour"] == 19 and any("19:00–20:00 по Москве" in x for x in r["fix"])
    assert not cc.analyze(_snap(_posts(24)), now=NOW).get("top")


def test_fresh_post_is_not_called_a_failure():
    """Вчерашний и сегодняшний посты ещё набирают просмотры."""
    posts = [{"id": 900, "date": NOW - timedelta(hours=1), "views": 3, "text": "Свежий?"}] + _posts(12)
    r = cc.analyze(_snap(posts), now=NOW)
    assert r["views"] == 1000 and not any("снижаются" in x for x in r["fix"])


def test_report_escapes_channel_text():
    posts = _posts(12, views=lambda i: 9000 if i == 3 else 1000, text=lambda i: "<b>Акция</b> & \"чай\"?")
    text = cc.report_text(cc.analyze({**_snap(posts), "title": "<i>Чай</i>"}, now=NOW))
    assert "&lt;i&gt;Чай" in text and "&lt;b&gt;Акция" in text and "<i>" not in text
    assert "https://t.me/shop/497" in text and "в 9,0 раза больше" in text


# ── Посты ──────────────────────────────────────────────────────────────────


class _AI:
    def __init__(self, posts):
        self.posts, self.seen = posts, []

    async def __call__(self, system, user):
        self.seen.append((system, user))
        if system == ca._SYSTEM_PROFILE:
            return json.dumps({"topic": "Мебель на заказ", "audience": "семьи", "tone": "спокойный",
                               "pillars": [{"name": "Советы", "weight": 3}, {"name": "Примеры", "weight": 1}]},
                              ensure_ascii=False)
        return self.posts


GOOD = ["Стол из дуба служит дольше, если раз в год пройтись по нему маслом. Это займёт полчаса.",
        "Шкаф до потолка вмещает больше и не копит пыль сверху. Проверьте высоту до заказа.",
        "Какой стул удобнее для работы? Проверьте просто: ступни стоят на полу, спина касается опоры."]


def _batch(texts):
    return json.dumps({"posts": texts}, ensure_ascii=False)


def test_three_posts_are_written_from_the_channel_itself():
    ai = _AI(_batch(GOOD))
    snap = cc._snapshot_out(_snap(_posts(12)), None)
    assert asyncio.run(cc.write_posts(snap, complete=ai)) == GOOD
    system, user = ai.seen[-1]
    assert "Как выбрать стол" in system + user and "Не выдумывай цены" in system + user


def test_news_channel_gets_no_made_up_posts():
    ai = _AI(_batch(GOOD))
    snap = {**cc._snapshot_out(_snap(_posts(12)), None), "title": "Новости Москвы",
            "about": "Главные новости города"}
    assert asyncio.run(cc.write_posts(snap, complete=ai)) == []


# ── Вход в боте ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("text", ["@shop_mebel", " @shop_mebel ", "https://t.me/shop_mebel",
                                  "t.me/s/shop_mebel", "https://t.me/shop_mebel/125", "telegram.me/shop_mebel"])
def test_channel_name_alone_starts_a_checkup(text):
    from services.tg_ref import public_username
    assert door.CHANNEL_RE.fullmatch(text) and public_username(text.strip()) == "shop_mebel"


@pytest.mark.parametrize("text", ["привет @shop_mebel", "@shop_mebel @other_shop", "https://t.me/+AbCdEf123",
                                  "https://t.me/c/123456/7", "/start", "shop_mebel", "https://site.ru/shop"])
def test_other_messages_are_left_to_other_handlers(text):
    assert not door.CHANNEL_RE.fullmatch(text)


def test_newcomer_sees_the_checkup_before_goals():
    from bot.handlers.start import _onboarding_goal_message
    from services import onboarding
    text, kb = _onboarding_goal_message({"goals": onboarding.goals_payload()})
    assert "Пришлите его @имя" in text
    assert kb.inline_keyboard[0][0].callback_data == "ckp:ask:0"


def test_share_link_opens_this_checkup():
    checkup = {"token": "a-B_9", "report": {"title": "Чай & кофе"}}

    class _Bot:
        async def me(self):
            return SimpleNamespace(username="infragram_bot")

    kb = asyncio.run(cc.report_markup(_Bot(), checkup))
    url = kb.inline_keyboard[0][0].url
    assert "infragram_bot%3Fstart%3Dck_a-B_9" in url and "%26" in url


def test_checkup_door_is_before_general_start_and_catch_alls():
    import main
    src = open(main.__file__, encoding="utf-8").read()
    assert src.index("channel_checkup_handler.router") < src.index("dp.include_router(start.router)")
