import ast
from pathlib import Path

import pytest

from bot.handlers import share_cards as cards
from services import inline_catalog as catalog


@pytest.mark.parametrize(("query", "keys"), [
    ("id:plans", ("plans",)), ("id:not_found", ()),
    ("быстрый старт", ("first",)), ("id:app", ("app",)),
    ("#клиенты канбан", ("deals",)), ("#старт подключение", ("checklist",)),
    ("<script>alert(1)</script>", ()), ("/", ()), ("z" * 500, ()),
])
def test_search_offers_only_public_editorial_cards(query, keys):
    assert tuple(c.key for c in cards.find_cards(query)) == keys


def test_cards_use_public_links_and_no_callbacks_or_web_app_button():
    results = [cards.make_result(card) for card in cards.CARDS]
    assert len({r.id for r in results}) == len(results)
    for r, c in zip(results, cards.CARDS):
        assert r.input_message_content.link_preview_options.is_disabled
        assert r.input_message_content.parse_mode == "HTML"
        rows = r.reply_markup.inline_keyboard
        assert rows[0][0].url == cards.BOT_URL + "?start=" + c.start
        if c.key in cards.POSTS:
            assert len(rows) == 1 and rows[0][0].text == cards.POSTS[c.key].cta
            continue
        assert rows[1][0].url == cards.CHANNEL_URL
        assert rows[2][0].switch_inline_query_current_chat == "#" + c.category
        assert rows[3][0].switch_inline_query == "id:" + c.key
        assert all(b.web_app is None and b.callback_data is None for row in rows for b in row)


@pytest.mark.asyncio
@pytest.mark.parametrize("username,query,count,start", [
    (cards.BOT_USERNAME.lower(), "", 0, "infragram_work"),
    (cards.BOT_USERNAME, "id:guard", 0, "pv_guard"),
    (cards.BOT_USERNAME, "publish id:guard", 0, "share_preview"),
    (cards.BOT_USERNAME, "owner-grant", 1, None),
    (cards.BOT_USERNAME, "other-grant", 0, "share_preview"),
    (cards.BOT_USERNAME, "publish id:unknown", 0, "share_preview"),
    ("mirrorbot", "", 0, None),
])
async def test_inline_dispatcher_previews_by_default_and_requires_publish(username, query, count, start):
    from aiogram import Bot, Dispatcher
    from aiogram.client.session.aiohttp import AiohttpSession
    from aiogram.methods import AnswerInlineQuery, GetMe
    from aiogram.types import Update, User

    class NoNetwork(AiohttpSession):
        sent = []

        async def make_request(self, bot, method, timeout=None):
            self.sent.append(method)
            if isinstance(method, GetMe):
                return User(id=123, is_bot=True, first_name="Fixture", username=username)
            assert isinstance(method, AnswerInlineQuery), type(method)
            return True

    if query in ("owner-grant", "other-grant"):
        query = cards._publish_previews.issue(
            42 if query == "owner-grant" else 99, catalog.BY_CARD_KEY["guard"],
        )

    # Mount the real handler on a new dispatcher per test.
    dp = Dispatcher()
    dp.inline_query.register(cards.public_share_cards)
    session = NoNetwork()
    async with Bot("123:test", session=session) as bot:
        update = Update.model_validate({
            "update_id": 734,
            "inline_query": {"id": "fixture", "query": query, "offset": "",
                             "from": {"id": 42, "is_bot": False, "first_name": "Tester"}},
        }, context={"bot": bot})
        await dp.feed_update(bot, update)
    assert [type(m) for m in session.sent] == [GetMe, AnswerInlineQuery]
    answer = session.sent[-1]
    assert answer.inline_query_id == "fixture"
    assert answer.is_personal and len(answer.results) == count
    assert not answer.next_offset
    assert (answer.button.start_parameter if answer.button else None) == start
    if count:
        assert answer.results[0].id.endswith("-guard")


def test_live_wiring_and_deep_links_match_the_catalog():
    root = Path(__file__).resolve().parents[1]
    main = (root / "main.py").read_text()
    assert "dp.include_router(share_cards.router)" in main
    assert '"inline_query"' in main.split("_allowed_updates =", 1)[1].split("]", 1)[0]

    start = ast.parse((root / "bot/handlers/start.py").read_text())
    cmd = next(n for n in ast.walk(start)
               if isinstance(n, ast.AsyncFunctionDef) and n.name == "cmd_start")
    links = {}
    for node in ast.walk(cmd):
        if not isinstance(node, ast.If) or not isinstance(node.test, ast.Compare):
            continue
        cond = node.test
        if not isinstance(cond.left, ast.Name) or cond.left.id != "start_param":
            continue
        value = cond.comparators[0]
        if not isinstance(value, ast.Constant) or not str(value.value).startswith("share_"):
            continue
        links[value.value] = {n.func.id for n in ast.walk(node)
                              if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    assert set(links) == {c.start for c in cards.CARDS if c.route is None}
    assert links["share_app"] == {"cmd_app"}
    assert links["share_plans"] == {"cmd_subscription"}


@pytest.mark.asyncio
@pytest.mark.parametrize("param", sorted(cards.SHARE_START_PARAMS | {"share_preview", "pv_invalid", "pvs_123", "infragram_work", "ws_pv_guard", "share_ops"}))
async def test_group_deep_links_stop_before_accessing_private_workflows(param):
    from types import SimpleNamespace
    from bot.handlers.start import cmd_start

    class NoPrivateReads:
        def __getattr__(self, name):
            raise AssertionError(f"group share link accessed {name}")

    message = SimpleNamespace(text="/start " + param, chat=SimpleNamespace(type="group"))
    await cmd_start(message, NoPrivateReads())


@pytest.mark.asyncio
@pytest.mark.parametrize(("username", "enabled", "opt_out", "writes"), [
    (cards.BOT_USERNAME, False, False, 1),
    (cards.BOT_USERNAME, True, False, 0),
    ("other_bot", False, False, 0),
    (cards.BOT_USERNAME, False, True, 0),
])
async def test_activation_is_scoped_minimal_and_idempotent(monkeypatch, username, enabled, opt_out, writes):
    from aiogram import Bot
    from aiogram.client.session.aiohttp import AiohttpSession
    from aiogram.methods import GetMe, SetMySettings
    from aiogram.types import BotFullInfo

    monkeypatch.setenv("INFRAGRAM_AUTO_INLINE", "0" if opt_out else "1")
    assert 1 <= len(cards.INLINE_PLACEHOLDER.encode("utf-8")) <= 40

    class NoNetwork(AiohttpSession):
        calls = []
        active = enabled

        async def make_request(self, bot, method, timeout=None):
            self.calls.append(method)
            if isinstance(method, GetMe):
                return BotFullInfo(
                    id=123, is_bot=True, first_name="Fixture", username=username,
                    supports_inline_queries=self.active, can_join_groups=True,
                    can_read_all_group_messages=False, supports_guest_queries=False,
                    needs_inline_query_location=False, can_connect_to_business=False,
                    has_main_web_app=True, has_topics_enabled=False,
                    allows_users_to_create_topics=False, has_topic_sidebar=False,
                    can_manage_bots=False, supports_join_request_queries=False,
                )
            assert isinstance(method, SetMySettings)
            self.active = True
            return True

    session = NoNetwork()
    async with Bot("123:test", session=session) as bot:
        await cards.ensure_public_inline(bot)
        await cards.ensure_public_inline(bot)
    sets = [m for m in session.calls if isinstance(m, SetMySettings)]
    assert len(sets) == writes
    for method in sets:
        assert method.model_dump(exclude_none=True) == {
            "supports_inline_queries": True,
            "inline_query_placeholder": cards.INLINE_PLACEHOLDER,
            "needs_inline_query_location": False,
        }


def test_new_cards_have_distinct_private_routes_supported_by_real_mini_app():
    import re
    root = Path(__file__).resolve().parents[1]
    js = (root / "mini_app/index.html").read_text()
    action = js.split("function runPulseAction(a)", 1)[1].split("async function recoverNudgeOpen", 1)[0]
    new_cards = [c for c in catalog.CARDS if c.route]
    assert len(new_cards) >= 20
    assert len({c.route for c in new_cards}) == len(new_cards)
    assert len({c.start for c in new_cards}) == len(new_cards)
    for card in new_cards:
        assert re.fullmatch(r"[a-z0-9_:-]+", card.route)
        kind, _, key = card.route.partition(":")
        assert f"k==='{kind}'" in action
        if kind == "section":
            assert f'data-section="{key}"' in js
        assert catalog.BY_START[card.start] is card


def test_catalog_menu_covers_every_category_and_query():
    text, menu = cards.preview_catalog()
    assert str(len(catalog.CARDS)) in text
    keys = [cards.CardPreviewCb.unpack(btn.callback_data).key
            if btn.callback_data.startswith("igpv:") else ""
            for row in menu.inline_keyboard for btn in row]
    assert keys[:-1] == list(catalog.CATEGORIES) and keys[-1] == ""
    for key in keys[:-1]:
        matches = catalog.find_cards("#" + key)
        assert matches and {card.category for card in matches} == {key}


def test_catalog_paginates_hundreds_without_duplicates():
    from dataclasses import replace

    source = tuple(replace(catalog.CARDS[0], key=f"fixture_{i}") for i in range(325))
    seen = []
    i = 0
    while True:
        page, index, more = catalog.preview_page(source, i)
        assert index == i and 0 < len(page) <= catalog.PAGE_SIZE
        seen.extend(page)
        if not more:
            break
        i += 1
    assert seen == list(source)


def test_search_deep_link_carries_results_not_the_raw_query():
    raw_query = "каналы"
    matches = catalog.find_cards(raw_query)
    key = catalog.preview_start(raw_query)
    assert len(matches) > 1
    assert key.startswith(catalog.PREVIEW_SEARCH_PREFIX)
    assert raw_query not in key and len(key) <= 50
    recovered = catalog.search_cards_from_key(key)
    assert {c.key for c in recovered} == {c.key for c in matches}
    text, menu = cards.preview_catalog(key)
    assert "Результаты поиска" in text
    assert all(len(b.callback_data.encode()) <= 64 for row in menu.inline_keyboard for b in row)


def test_preview_is_exact_and_has_a_distinct_publish_step():
    for card in catalog.CARDS:
        preview, kb = cards.preview_card(card, user_id=100)
        article = cards.make_result(card)
        assert article.input_message_content.message_text in preview
        sent_rows = article.reply_markup.inline_keyboard
        preview_rows = kb.inline_keyboard[:len(sent_rows)]
        assert [[b.text for b in row] for row in preview_rows] == [
            [b.text for b in row] for row in sent_rows]
        assert all(b.callback_data == "igpv:inspect::0" and not b.url
                   for row in preview_rows for b in row)
        btn = kb.inline_keyboard[len(sent_rows)][0]
        assert btn.text == "Выбрать чат для публикации"
        assert cards._publish_previews.select(100, btn.switch_inline_query) is card
        assert cards._publish_previews.select(101, btn.switch_inline_query) is None
        personal = kb.inline_keyboard[len(sent_rows) + 1][0]
        assert personal.text == "Открыть для себя"
        assert personal.url == sent_rows[0][0].url
        assert not btn.url
    assert cards._publish_previews.select(100, "publish id:guard") is None


def test_publish_grants_expire_are_bounded_and_allow_telegram_retries():
    now = [0.0]
    cache = catalog.PublishPreviews(ttl=5, maximum=2, clock=lambda: now[0])
    card = catalog.BY_CARD_KEY["guard"]
    old = cache.issue(42, card)
    second = cache.issue(42, card)
    assert cache.select(42, second) is card
    assert cache.select(42, second) is card
    newest = cache.issue(99, card)
    assert cache.select(42, old) is None
    assert cache.select(42, newest) is None
    assert cache.select(99, newest) is card
    now[0] = 5.0
    assert cache.select(99, newest) is None


@pytest.mark.asyncio
async def test_private_catalog_card_builds_a_fixed_webapp_url(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    import config
    from bot.handlers.start import _open_shared_app_section

    monkeypatch.setattr(config, "MINI_APP_URL", "https://infragram.up.railway.app/miniapp/?discard=1#old")
    msg = SimpleNamespace(answer=AsyncMock())
    card = catalog.BY_START["share_deals"]
    await _open_shared_app_section(msg, card)
    markup = msg.answer.await_args.kwargs["reply_markup"]
    assert markup.inline_keyboard[0][0].web_app.url == "https://infragram.up.railway.app/miniapp/?open=deals#deals"


@pytest.mark.asyncio
async def test_private_preview_issues_grant_for_message_sender_only():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    msg = SimpleNamespace(chat=SimpleNamespace(type="private"), from_user=SimpleNamespace(id=314),
                          answer=AsyncMock())
    await cards.open_card_preview(msg, "pv_jobs")
    kb = msg.answer.await_args.kwargs["reply_markup"]
    query, = (b.switch_inline_query for row in kb.inline_keyboard for b in row
              if b.switch_inline_query)
    assert cards._publish_previews.select(314, query) is catalog.BY_CARD_KEY["jobs"]
    assert cards._publish_previews.select(315, query) is None

    group = SimpleNamespace(chat=SimpleNamespace(type="group"), answer=AsyncMock())
    await cards.open_card_preview(group, "pv_jobs")
    group.answer.assert_not_awaited()


@pytest.mark.asyncio
async def test_share_preview_keeps_search_page_and_rejects_forged_position():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    key = catalog.search_key(catalog.CARDS)
    expected, page, _ = catalog.preview_page(catalog.CARDS, 1)
    _, listing = cards.preview_catalog(key, page)
    msg = SimpleNamespace(edit_text=AsyncMock())
    cb = SimpleNamespace(from_user=SimpleNamespace(id=426), message=msg, answer=AsyncMock())
    original = listing.inline_keyboard[0][0]
    selected = cards.CardPreviewCb.unpack(original.callback_data)
    await cards.browse_card_preview(cb, selected)
    text, = msg.edit_text.await_args.args
    kb = msg.edit_text.await_args.kwargs["reply_markup"]
    assert cards.card_text(expected[0]) in text
    assert [b.text for b in kb.inline_keyboard[-1]][0] == "← К результатам"
    await cards.browse_card_preview(cb, cards.CardPreviewCb.unpack(kb.inline_keyboard[-1][0].callback_data))
    assert msg.edit_text.await_args.kwargs["reply_markup"] == listing
    for k, p in [(f"{key}.9", page), (selected.key, 999), ("pvs_stale.0", page)]:
        await cards.browse_card_preview(cb, cards.CardPreviewCb(action="card_s", key=k, page=p))
        assert not any(b.switch_inline_query for row in msg.edit_text.await_args.kwargs["reply_markup"].inline_keyboard for b in row)


def test_editorial_posts_use_one_navigation_only_contextual_button_and_real_routes():
    expected = {"accounts": "section:accounts", "invite": "invite", "jobs": "operation", "geo": "geo"}
    assert set(cards.POSTS) == set(expected)
    for key, route in expected.items():
        card = catalog.BY_CARD_KEY[key]
        assert catalog.BY_START[card.start].route == route
        result = cards.make_result(card)
        text = result.input_message_content.message_text
        assert all(tag in text for tag in ("<i>", "<b>", "<blockquote>"))
        assert len(text) < 4096
        rows = result.reply_markup.inline_keyboard
        assert len(rows) == len(rows[0]) == 1
        button = rows[0][0]
        assert button.text == cards.POSTS[key].cta and button.style == "primary"
        assert not button.callback_data and not button.web_app and not button.switch_inline_query
        preview, preview_buttons = cards.preview_card(card, user_id=411)
        assert preview_buttons.inline_keyboard[0][0].style == "primary"
        assert text in preview and "ещё ничего не отправлено" in preview


@pytest.mark.asyncio
async def test_editorial_start_button_does_not_land_on_home(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    import config
    from bot.handlers import start

    monkeypatch.setattr(config, "MINI_APP_URL", "https://example.test/miniapp/")
    for key in cards.POSTS:
        card = catalog.BY_CARD_KEY[key]
        message = SimpleNamespace(answer=AsyncMock())
        await start._open_shared_app_section(message, card)
        keys = message.answer.await_args.kwargs["reply_markup"]
        assert keys.inline_keyboard[0][0].text == cards.POSTS[key].cta
        assert keys.inline_keyboard[0][0].web_app.url.endswith("#" + card.route)
