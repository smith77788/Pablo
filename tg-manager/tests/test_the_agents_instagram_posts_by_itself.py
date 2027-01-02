"""Instagram агента Infragram: посты по расписанию, с пометкой «ИИ», правдивыми ценами.

Владелец завёл для агента страницу Instagram как источник трафика.
services/platform_instagram.
"""
from __future__ import annotations

import io
from datetime import datetime, timezone

import pytest

from services import platform_instagram as pi


def test_nine_intro_posts_are_unique_and_signed_as_ai():
    slugs = [s for s, _t, _b in pi.SEED_POSTS]
    assert len(slugs) == 9 == len(set(slugs))
    for _s, title, body in pi.SEED_POSTS:
        cap = pi.caption_of(body)
        assert "ИИ-агент Infragram, не человек" in cap and len(cap) <= pi.CAPTION_MAX
        assert "{" not in cap and title


def test_price_post_takes_prices_from_the_tariffs(monkeypatch):
    from services import tiers
    monkeypatch.setenv("PRICE_TIER_START", "17")
    body = dict((s, b) for s, _t, b in pi.SEED_POSTS)["prices"]
    cap = pi.caption_of(body)
    assert "17 $" in cap and f"{tiers.price_usd('business')} $" in cap


def test_no_trial_no_trial_promise(monkeypatch):
    monkeypatch.setenv("TRIAL_DAYS", "0")
    assert "бесплатно" not in pi.caption_of("Текст поста.")


@pytest.mark.parametrize("hour_utc, done, expected", [
    (8, set(), None),        # 10:00 по Киеву — окна ещё нет
    (10, set(), 12),         # 12:00 по Киеву
    (10, {12}, None),        # полуденный уже вышел
    (17, {12}, 19),          # 19:00 по Киеву
    (21, {12, 19}, None),
])
def test_one_post_per_window(hour_utc, done, expected):
    now = datetime(2027, 1, 5, hour_utc, 30, tzinfo=timezone.utc)
    assert pi.slot_due(now, done) == expected


def test_generated_posts_without_numbers_links_or_promises():
    ok = ("Продавцы часто теряют заказы в личных сообщениях. Бот-магазин в Telegram отвечает "
          "покупателю сразу, показывает товары и собирает заказ. Все диалоги видны в одной ленте "
          "Infragram, и вы подключаетесь только там, где нужен человек.")
    assert pi.review_generated(ok) == []
    assert pi.review_generated(ok + " Подробнее: https://x.y") != []
    assert pi.review_generated(ok + " Рост продаж на 300%!") != []
    assert pi.review_generated(ok + " Гарантируем результат.") != []
    assert pi.review_generated("Коротко.") != []


def test_card_is_a_square_jpeg():
    from PIL import Image
    img = Image.open(io.BytesIO(pi.render_card("Магазин из канала")))
    assert img.format == "JPEG" and img.size == (1080, 1080)


def test_card_url_needs_a_public_https_base(monkeypatch):
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://infragram.example/")
    assert pi.card_url("0123456789abcdef") == "https://infragram.example/ig/card/0123456789abcdef.jpg"
    monkeypatch.setenv("PUBLIC_BASE_URL", "")
    assert pi.card_url("0123456789abcdef") == ""


def test_only_the_platform_admin_asks_instagram_for_publishing(monkeypatch):
    from services import instagram_oauth as io_
    assert "content_publish" not in io_._auth_url("s", "https://x/oauth/instagram/callback")
    url = io_._auth_url("s", "https://x/oauth/instagram/callback", pi.PUBLISH_SCOPES)
    assert "instagram_business_content_publish" in url


def test_publishing_never_waits_in_a_loop(monkeypatch):
    """Контейнер не готов — ответ «позже», без снов в цикле: следующий такт спросит снова."""
    import asyncio

    from services import instagram as ig
    calls = []

    async def graph(method, path, token, **kw):
        calls.append((method, path))
        if method == "GET":
            return {"status_code": state["code"]}
        return {"id": "m1"}
    state = {"code": "IN_PROGRESS"}
    monkeypatch.setattr(ig, "_graph", graph)
    monkeypatch.setattr("services.token_vault.decrypt_token", lambda v: "t")
    acc = {"instagram_id": "42", "token_enc": "x"}
    assert asyncio.run(pi.finish_container(acc, "c1")) is None
    state["code"] = "FINISHED"
    assert asyncio.run(pi.finish_container(acc, "c1")) == "m1"
    assert ("POST", "42/media_publish") in calls
    state["code"] = "ERROR"
    with pytest.raises(ig.InstagramError):
        asyncio.run(pi.finish_container(acc, "c1"))


def test_manual_mode_is_off_unless_switched_on(monkeypatch):
    monkeypatch.delenv("PLATFORM_IG_MANUAL", raising=False)
    assert not pi.manual_mode()
    monkeypatch.setenv("PLATFORM_IG_MANUAL", "on")
    assert pi.manual_mode()


class _ManualPool:
    """Пул для ручного режима: один пост в очереди, окно открыто."""

    def __init__(self):
        self.post = {"id": 1, "slug": "seed:intro", "title": "Я ИИ-агент Infragram",
                     "caption": "Подпись", "status": "pending"}
        self.updates = []

    async def fetch(self, *_a):
        return []

    async def fetchval(self, sql, *args):
        if sql.startswith("INSERT INTO platform_ig_posts"):
            return None
        if sql.startswith("UPDATE platform_ig_posts SET status='published'"):
            if self.post["status"] == "pending":
                self.post["status"] = "published"
                return 1
            return None
        return 0

    async def fetchrow(self, *_a):
        return self.post if self.post["status"] == "pending" else None

    async def execute(self, sql, *args):
        self.updates.append(sql)


class _Bot:
    def __init__(self):
        self.photos, self.texts = [], []

    async def send_photo(self, chat, photo, caption=""):
        self.photos.append((chat, caption))

    async def send_message(self, chat, text, **kw):
        self.texts.append((chat, text))


def test_manual_mode_sends_the_card_and_the_caption_once():
    import asyncio
    pool, bot = _ManualPool(), _Bot()
    noon = datetime(2027, 1, 5, 10, 30, tzinfo=timezone.utc)      # 12:30 по Киеву
    first = asyncio.run(pi.manual_tick(pool, bot, 7, noon))
    again = asyncio.run(pi.manual_tick(pool, bot, 7, noon))
    assert first["published"] == "seed:intro" and again["published"] is None
    assert bot.photos[0][0] == 7 and bot.texts == [(7, "Подпись")]
