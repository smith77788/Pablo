import ast
from pathlib import Path

import pytest

from bot.handlers import share_cards as cards


@pytest.mark.parametrize(("query", "keys"), [
    ("", ("app", "first", "operations", "guard", "plans")), ("ТАРИФ", ("plans",)),
    ("быстрый старт", ("first",)), ("app", ("app",)),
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
        assert rows[1][0].url == cards.CHANNEL_URL
        assert rows[2][0].switch_inline_query == ""
        assert all(b.web_app is None and b.callback_data is None for row in rows for b in row)


@pytest.mark.asyncio
@pytest.mark.parametrize("username,expected", [(cards.BOT_USERNAME.lower(), 5), ("mirrorbot", 0)])
async def test_inline_dispatcher_sends_only_a_private_cache_answer(username, expected):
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

    # Mount the real handler on a new dispatcher per test.
    dp = Dispatcher()
    dp.inline_query.register(cards.public_share_cards)
    session = NoNetwork()
    async with Bot("123:test", session=session) as bot:
        update = Update.model_validate({
            "update_id": 734,
            "inline_query": {"id": "fixture", "query": "", "offset": "",
                             "from": {"id": 42, "is_bot": False, "first_name": "Tester"}},
        }, context={"bot": bot})
        await dp.feed_update(bot, update)
    assert [type(m) for m in session.sent] == [GetMe, AnswerInlineQuery]
    answer = session.sent[-1]
    assert answer.inline_query_id == "fixture"
    assert answer.is_personal and len(answer.results) == expected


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
    assert set(links) == {c.start for c in cards.CARDS}
    assert links["share_app"] == {"cmd_app"}
    assert links["share_plans"] == {"cmd_subscription"}


@pytest.mark.asyncio
@pytest.mark.parametrize("param", sorted(cards.SHARE_START_PARAMS))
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
