"""Операционный пульт в любом чате: bot/handlers/inline_panel.py.

Что стережёт файл:
  * пульт отвечает только владельцу (чужое нажатие ничего не читает);
  * в общем чате в сообщение не попадают названия, которые писал владелец;
  * отмена и подтверждение идут вторым нажатием, а запуск — только после
    экрана подтверждения;
  * пульт узнаёт чат, куда его отправили, по id inline-сообщения;
  * каждая кнопка укладывается в 64 байта Telegram даже на длинной цели;
  * быстрый запуск ставит операцию через operation_bus.submit с теми же
    параметрами, что ветки бота.
"""
from __future__ import annotations

import base64
import struct
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from bot.handlers import inline_panel as panel
from services import chat_quick_launch as quick
from services import op_owner_controls as controls


def _op(**kw):
    row = {"id": 77, "op_type": "bulk_join", "status": "running", "label": "Секретный проект Х",
           "done_items": 3, "total_items": 10, "pause_requested": False, "scheduled_for": None,
           "requires_approval": False, "approved_at": None, "retry_count": 0, "max_retries": 2}
    row.update(kw)
    return row


def _counts():
    return {"running": 1, "waiting": 2, "attention": 1, "done": 4, "issues": 0}


class FakePool:
    def __init__(self, op=None, ops=None):
        self.op, self.ops = op, ops if ops is not None else []
        self.fetchrow = AsyncMock(side_effect=self._fetchrow)
        self.fetch = AsyncMock(side_effect=self._fetch)
        self.fetchval = AsyncMock(return_value=None)
        self.execute = AsyncMock(return_value="UPDATE 0")

    async def _fetchrow(self, sql, *args):
        if "count(*)" in sql:
            return _counts()
        return self.op

    async def _fetch(self, sql, *args):
        if "managed_channels" in sql or "tg_accounts" in sql:
            return []
        return self.ops


def _imid(owner: int, *, legacy: bool = False) -> str:
    raw = struct.pack("<iqq", 2, 55, 99) if legacy else struct.pack("<iqiq", 2, owner, 555, 12345)
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _buttons(markup):
    return [b for row in markup.inline_keyboard for b in row]


def test_owner_tag_binds_the_panel_to_one_person_without_leaking_the_id():
    tag = panel.owner_tag(4242)
    assert tag == panel.owner_tag(4242) and len(tag) == 6
    assert "4242" not in tag
    assert panel.is_owner(tag, 4242) and not panel.is_owner(tag, 4243)
    assert not panel.is_owner("", 4242)


@pytest.mark.asyncio
async def test_a_stranger_pressing_the_panel_reads_and_changes_nothing():
    pool = FakePool(op=_op())
    cb = SimpleNamespace(from_user=SimpleNamespace(id=999), inline_message_id="x", message=None,
                         answer=AsyncMock())
    data = panel.PanelCb(v="a", k="cancel.77.1;all", o=panel.owner_tag(1), d=1)
    bot = SimpleNamespace(edit_message_text=AsyncMock())
    await panel.panel_callback(cb, data, bot, pool)
    assert cb.answer.await_args.kwargs.get("show_alert") is True
    pool.fetchrow.assert_not_awaited()
    pool.fetch.assert_not_awaited()
    bot.edit_message_text.assert_not_awaited()


def test_shared_chats_get_the_discreet_view_and_saved_messages_the_full_one():
    assert panel.discreet_for("sender") is False
    for kind in ("private", "group", "supergroup", "channel", None):
        assert panel.discreet_for(kind) is True
    row = _op()
    discreet, _ = panel.detail_screen(panel._Ctx("abc123", True), row)
    full, _ = panel.detail_screen(panel._Ctx("abc123", False), row)
    assert "Секретный" not in discreet and "#77" in discreet and "3 из 10" in discreet
    assert "Секретный проект Х" in full


@pytest.mark.asyncio
async def test_cancel_needs_a_second_press_and_then_goes_through_the_one_door(monkeypatch):
    pool = FakePool(op=_op())
    cancel = AsyncMock(return_value=(True, "Операция отменена."))
    monkeypatch.setitem(controls.ACTIONS, "cancel", cancel)
    c = panel._Ctx(panel.owner_tag(1), True)
    text, markup, note = await panel.render(pool, 1, c, "a", "cancel.77.0;all")
    assert "необратима" in text and not note
    cancel.assert_not_awaited()
    yes = panel.PanelCb.unpack(_buttons(markup)[0].callback_data)
    assert (yes.v, yes.k) == ("a", "cancel.77.1;all")
    _, _, note = await panel.render(pool, 1, c, yes.v, yes.k)
    cancel.assert_awaited_once_with(pool, 77, 1)
    assert note == "Операция отменена."


@pytest.mark.parametrize("status,extra,expected", [
    ("waiting_approval", {}, ["approve", "cancel"]),
    ("paused", {}, ["resume", "cancel"]),
    ("running", {}, ["pause", "cancel"]),
    ("running", {"pause_requested": True}, ["resume", "cancel"]),
    ("pending", {}, ["pause", "cancel"]),
    ("pending", {"scheduled_for": "x"}, ["pause", "run_now", "cancel"]),
    ("pending", {"requires_approval": True}, ["cancel"]),
    ("done", {}, []),
    ("partial", {}, []),
])
def test_only_honest_actions_are_offered(status, extra, expected):
    assert controls.available(_op(status=status, **extra)) == expected


@pytest.mark.asyncio
async def test_every_control_is_scoped_by_owner_in_the_query_itself():
    pool = FakePool()
    pool.fetchrow = AsyncMock(return_value={"id": 1, "status": "paused", "op_type": "check_accounts_health"})
    for fn in (controls.pause, controls.resume, controls.run_now, controls.approve):
        await fn(pool, 1, 42)
        sql, op_id, owner = pool.fetchrow.await_args.args
        assert "owner_id=$2" in sql and (op_id, owner) == (1, 42)
    resume_sql = [c.args[0] for c in pool.fetchrow.await_args_list if "status='paused'" in c.args[0]
                  and "pending" in c.args[0]][0]
    assert "scheduled_for" not in resume_sql  # возобновление не сдвигает время запуска
    pool.acquire = MagicMock()
    conn = MagicMock()
    pool.acquire.return_value.__aenter__.return_value = conn
    conn.execute = pool.execute
    conn.fetchrow = AsyncMock(return_value={"running": 0, "other": 0})
    await controls.pause_all(pool, 42)
    conn.transaction.assert_called_once_with()
    conn.execute.assert_awaited_once()
    conn.fetchrow.assert_awaited_once()
    assert all("owner_id=$1" in c.args[0] and c.args[1:] == (42,)
               for c in (conn.execute.await_args, conn.fetchrow.await_args))


def test_the_chat_is_recovered_from_the_inline_message_id():
    assert quick.chat_from_inline_message_id(_imid(-1234567890)) == 1234567890
    assert quick.chat_from_inline_message_id(_imid(-1001234567890)) == 1234567890
    assert quick.chat_from_inline_message_id(_imid(777)) is None       # личная переписка
    assert quick.chat_from_inline_message_id(_imid(0, legacy=True)) is None
    assert quick.chat_from_inline_message_id("не base64 !!") is None


@pytest.mark.asyncio
async def test_this_chat_is_resolved_through_telegram_when_the_bot_is_inside():
    bot = SimpleNamespace(get_chat=AsyncMock(return_value=SimpleNamespace(
        username="my_group", invite_link=None, title="Моя группа")))
    target = await quick.resolve_chat(bot, FakePool(), 1, 1234567890)
    assert target.ref == "@my_group" and target.chat == 1234567890
    assert bot.get_chat.await_args.args[0] == -1001234567890


@pytest.mark.asyncio
async def test_unknown_chat_asks_to_name_it_instead_of_guessing():
    bot = SimpleNamespace(get_chat=AsyncMock(side_effect=RuntimeError("chat not found")))
    target = await quick.resolve_chat(bot, FakePool(), 1, 1234567890)
    assert target.ref == ""
    text, markup = panel.launcher_screen(panel._Ctx("abc123", True), target)
    assert "узнать не удалось" in text
    assert not any(b.callback_data and b.callback_data.startswith("igp:s:") for b in _buttons(markup))


@pytest.mark.parametrize("text,ref,post", [
    ("@some_channel", "@some_channel", None),
    ("https://t.me/some_channel", "@some_channel", None),
    ("t.me/some_channel/123", "@some_channel", 123),
    ("t.me/s/some_channel/9", "@some_channel", 9),
])
def test_targets_are_parsed(text, ref, post):
    t = quick.parse_target(text)
    assert (t.ref, t.post) == (ref, post)


@pytest.mark.parametrize("text", ["", "привет", "@ab", "t.me/+AbCdEf", "https://example.com/x"])
def test_non_targets_are_rejected(text):
    assert quick.parse_target(text) is None


def test_every_button_fits_telegram_limit_on_the_longest_targets():
    c = panel._Ctx(panel.owner_tag(1), True)
    for target in (quick.Target("a" * 32, 2_147_483_647), quick.Target(chat=10 ** 13 - 1, post=2_147_483_647)):
        for screen in (panel.launcher_screen(c, target),
                       panel.size_screen(c, quick.QUICK_OPS["vw"], target),
                       panel.launch_confirm_screen(c, quick.QUICK_OPS["lv"], 2, target)):
            for b in _buttons(screen[1]):
                if b.callback_data:
                    assert len(b.callback_data.encode()) <= 64, b.callback_data


@pytest.mark.asyncio
async def test_launch_goes_through_confirmation_and_the_bus(monkeypatch):
    from services import operation_bus

    submit = AsyncMock(return_value=901)
    monkeypatch.setattr(operation_bus, "submit", submit)
    monkeypatch.setattr(quick, "pick_accounts", AsyncMock(return_value=[11, 12]))
    pool = FakePool(op=_op(id=901, status="pending", op_type="bulk_join"))
    c = panel._Ctx(panel.owner_tag(5), True)
    text, markup, _ = await panel.render(pool, 5, c, "c", "jn1.some_group.")
    assert "Подтвердите запуск" in text
    submit.assert_not_awaited()
    go = panel.PanelCb.unpack(_buttons(markup)[0].callback_data)
    assert go.v == "x"
    text, _, note = await panel.render(pool, 5, c, go.v, go.k)
    args, kwargs = submit.await_args
    assert args[1:4] == (5, "bulk_join", {"links": ["@some_group"], "account_ids": [11, 12],
                                          "delay_mode": "smart"})
    assert kwargs["total_items"] == 2
    assert "#901" in note and "Готовых аккаунтов нашлось 2 из 20" in note


@pytest.mark.asyncio
async def test_leave_and_post_actions_build_the_params_the_executors_read(monkeypatch):
    from services import operation_bus

    submit = AsyncMock(return_value=5)
    monkeypatch.setattr(operation_bus, "submit", submit)
    monkeypatch.setattr(quick, "pick_accounts", AsyncMock(return_value=[1]))
    await quick.launch(FakePool(), 9, quick.QUICK_OPS["lv"], quick.Target("grp"), 2)
    assert submit.await_args.args[2:4] == ("bulk_leave", {"channels": ["@grp"], "account_ids": [1],
                                                          "proxy_mode": "bound"})
    await quick.launch(FakePool(), 9, quick.QUICK_OPS["rf"], quick.Target("chan", 44), 0)
    assert submit.await_args.args[2:4] == ("boost_reactions", {"channel": "@chan", "msg_id": 44,
                                                               "emoji": "🔥", "account_ids": [1]})
    op_id, note = await quick.launch(FakePool(), 9, quick.QUICK_OPS["vw"], quick.Target("chan"), 0)
    assert op_id is None and "ссылка на пост" in note


def test_there_is_no_fleet_report_action():
    """Жалоба флотом на чат — координированный снос цели; в пульт её не ставим."""
    assert not any(op.op_type in {"mass_report", "report_peer", "strike"} for op in quick.QUICK_OPS.values())


@pytest.mark.asyncio
async def test_op_number_query_returns_that_operation():
    pool = FakePool(op=_op(id=314))
    results = await panel.build_results(pool, 1, "#314", "sender")
    assert [r.id for r in results] == ["igp-op-314"]


@pytest.mark.asyncio
async def test_saved_message_snapshot_links_to_private_workspace_without_dead_buttons():
    pool = FakePool(op=_op(id=314))
    result, = await panel.build_results(pool, 1, "#314", "sender")
    buttons = _buttons(result.reply_markup)
    assert len(buttons) == 1 and not buttons[0].callback_data
    assert buttons[0].url == "https://t.me/MEXAHI3MBOT?start=infragram_work"


@pytest.mark.asyncio
async def test_inline_dispatcher_answers_with_the_live_panel_and_an_app_button(monkeypatch):
    from aiogram import Bot, Dispatcher
    from aiogram.client.session.aiohttp import AiohttpSession
    from aiogram.methods import AnswerInlineQuery, GetMe
    from aiogram.types import Update, User

    from bot.handlers import share_cards as cards

    monkeypatch.setattr(panel, "results_button", lambda q: None)

    class NoNetwork(AiohttpSession):
        sent = []

        async def make_request(self, bot, method, timeout=None):
            self.sent.append(method)
            if isinstance(method, GetMe):
                return User(id=123, is_bot=True, first_name="F", username=cards.BOT_USERNAME)
            return True

    dp = Dispatcher()
    dp.inline_query.register(cards.public_share_cards)
    session = NoNetwork()
    async with Bot("123:test", session=session) as bot:
        update = Update.model_validate({
            "update_id": 1, "inline_query": {"id": "q", "query": "", "offset": "", "chat_type": "sender",
                                             "from": {"id": 42, "is_bot": False, "first_name": "T"}},
        }, context={"bot": bot})
        await dp.feed_update(bot, update, pool=FakePool(ops=[_op()]))
    answer = session.sent[-1]
    assert isinstance(answer, AnswerInlineQuery) and answer.is_personal
    assert answer.results[0].id == "igp-home"


@pytest.mark.parametrize("query", ["", "разделы", "id:guard", "не доверять ссылке"])
def test_button_above_results_hands_off_to_authenticated_private_app(monkeypatch, query):
    import config
    monkeypatch.setattr(config, "MINI_APP_URL", "https://infragram.example/miniapp/")
    button = panel.results_button(query)
    assert button.web_app is None
    assert button.start_parameter == "share_ops"


@pytest.mark.asyncio
async def test_private_app_button_opens_the_app_home_without_an_identity_token(monkeypatch):
    import config
    from bot.handlers import start

    monkeypatch.setattr(config, "MINI_APP_URL", "https://infragram.example/miniapp/?ignore=1")
    message = SimpleNamespace(answer=AsyncMock())
    await start.cmd_app(message)
    keyboard = message.answer.await_args.kwargs["reply_markup"].inline_keyboard
    assert keyboard[0][0].web_app.url == "https://infragram.example/miniapp/"
    assert keyboard[0][0].callback_data is None


@pytest.mark.asyncio
@pytest.mark.parametrize("chat_type", ["private", "group", "supergroup", "channel", None])
async def test_shared_inline_cards_launch_in_chat_without_leaking_workspace_data(chat_type):
    # В общем чате пульт отдаёт две карточки: действия «с этим чатом» (кнопки,
    # привязанные к владельцу, без единой приватной строки) и ссылку в бот за
    # остальным. Ни одна не читает базу и не зависит от запроса.
    pool = FakePool(op=_op(label="private-fixture"), ops=[_op(label="private-fixture")])
    for query in ("", "#77", "флот", "операции", "неприменимый запрос"):
        results = await panel.build_results(pool, 42, query, chat_type)
        assert [r.id for r in results] == ["igp-launch-here", "igp-private-workspace"]
        for r in results:
            body = " ".join((r.title, r.description, r.input_message_content.message_text))
            assert "private-fixture" not in body and "#77" not in body
        launch, workspace = results
        assert any(b.callback_data and panel.PanelCb.unpack(b.callback_data).o == panel.owner_tag(42)
                   for b in _buttons(launch.reply_markup))
        ws = _buttons(workspace.reply_markup)
        assert len(ws) == 1 and ws[0].url == "https://t.me/MEXAHI3MBOT?start=infragram_work"
    pool.fetchrow.assert_not_awaited()
    pool.fetch.assert_not_awaited()


@pytest.mark.asyncio
async def test_inline_launch_actions_run_in_chat_while_dashboard_stays_private(monkeypatch):
    # На инлайн-сообщении в общем чате: действия запуска работают прямо тут и
    # правят то же сообщение, а снимки рабочего стола отбиваются всплывающим
    # окном и не трогают базу.
    pool = FakePool()
    bot = SimpleNamespace(edit_message_text=AsyncMock())
    render = AsyncMock(return_value=("экран запуска", None, ""))
    monkeypatch.setattr(panel, "render", render)

    launch_cb = SimpleNamespace(from_user=SimpleNamespace(id=42), message=None,
                                inline_message_id="imid", answer=AsyncMock())
    await panel.panel_callback(launch_cb, panel.PanelCb(v="t", k="", o=panel.owner_tag(42), d=1), bot, pool)
    assert render.await_args.kwargs["shared"] is True
    assert render.await_args.kwargs["inline_message_id"] == "imid"
    assert bot.edit_message_text.await_args.kwargs["inline_message_id"] == "imid"

    render.reset_mock()
    bot.edit_message_text.reset_mock()
    dash_cb = SimpleNamespace(from_user=SimpleNamespace(id=42), message=None,
                              inline_message_id="imid", answer=AsyncMock())
    await panel.panel_callback(dash_cb, panel.PanelCb(v="f", k="", o=panel.owner_tag(42), d=1), bot, pool)
    render.assert_not_awaited()
    bot.edit_message_text.assert_not_awaited()
    assert dash_cb.answer.await_args.kwargs.get("show_alert") is True
    pool.fetchrow.assert_not_awaited()
    pool.fetch.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_launch_in_a_shared_chat_keeps_the_op_number_out_of_the_message(monkeypatch):
    from services import operation_bus

    monkeypatch.setattr(operation_bus, "submit", AsyncMock(return_value=901))
    monkeypatch.setattr(quick, "pick_accounts", AsyncMock(return_value=[11, 12]))
    pool = FakePool(op=_op(id=901, status="pending", op_type="bulk_join", label="Секретный проект Х"))
    c = panel._Ctx(panel.owner_tag(5), True)
    text, _, note = await panel.render(pool, 5, c, "x", "jn1.some_group.", shared=True)
    assert "#901" not in text and "Секретный проект Х" not in text
    assert "поставлена в очередь" in text
    assert "#901" in note  # номер операции — только во всплывающем окне владельца


@pytest.mark.asyncio
@pytest.mark.parametrize("context", ["inline", "group", "different-private", "unknown", "own-private"])
async def test_only_authored_private_context_can_dispatch_owner_callback(monkeypatch, context):
    # This is a fake Telegram callback fixture: no live data or write.
    pool = FakePool()
    bot = SimpleNamespace(edit_message_text=AsyncMock())
    chat = {"group": ("supergroup", -9), "different-private": ("private", 99),
            "own-private": ("private", 42)}.get(context)
    msg = SimpleNamespace(chat=SimpleNamespace(type=chat[0], id=chat[1]), edit_text=AsyncMock()) if chat else None
    cb = SimpleNamespace(from_user=SimpleNamespace(id=42), message=msg,
                         inline_message_id="fixture" if context == "inline" else None,
                         answer=AsyncMock())
    data = panel.PanelCb(v="h", k="", o=panel.owner_tag(42), d=1)
    render = AsyncMock(return_value=("ok", None, ""))
    monkeypatch.setattr(panel, "render", render)
    await panel.panel_callback(cb, data, bot, pool)
    if context == "own-private":
        assert render.await_args.args[1] == 42
        assert msg.edit_text.await_count == 1
    else:
        render.assert_not_awaited()
        bot.edit_message_text.assert_not_awaited()
        assert cb.answer.await_args.kwargs.get("show_alert") is True


@pytest.mark.asyncio
async def test_run_now_requires_confirmation_before_touching_the_scheduled_time(monkeypatch):
    pool = FakePool(op=_op(status="pending", scheduled_for="synthetic-future"))
    execute = AsyncMock(return_value=(True, "Расписание снято."))
    monkeypatch.setitem(controls.ACTIONS, "run_now", execute)
    c = panel._Ctx(panel.owner_tag(1), True)
    text, markup, note = await panel.render(pool, 1, c, "a", "run_now.77.0;all")
    execute.assert_not_awaited()
    assert "Запустить сейчас" in text and not note
    yes = panel.PanelCb.unpack(_buttons(markup)[0].callback_data)
    assert (yes.v, yes.k) == ("a", "run_now.77.1;all")
    _, _, note = await panel.render(pool, 1, c, yes.v, yes.k)
    execute.assert_awaited_once_with(pool, 77, 1)
    assert note == "Расписание снято."


@pytest.mark.asyncio
async def test_run_now_rechecks_before_using_old_confirmation(monkeypatch):
    pool = FakePool(op=_op(status="pending", scheduled_for=None))
    execute = AsyncMock()
    monkeypatch.setitem(controls.ACTIONS, "run_now", execute)
    c = panel._Ctx(panel.owner_tag(1), True)
    _, _, note = await panel.render(pool, 1, c, "a", "run_now.77.1;all")
    execute.assert_not_awaited()
    assert "недоступно" in note


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_stage", ["write", "readback"])
async def test_inline_control_never_claims_no_change_if_receipt_is_unknown(monkeypatch, failure_stage):
    pool = FakePool()
    bot = SimpleNamespace(edit_message_text=AsyncMock())
    chat = SimpleNamespace(type="private", id=42)
    msg = SimpleNamespace(chat=chat, edit_text=AsyncMock())
    cb = SimpleNamespace(from_user=SimpleNamespace(id=42), message=msg,
                         inline_message_id=None, answer=AsyncMock())
    read = AsyncMock(side_effect=[_op(status="pending"), RuntimeError("synthetic readback failure")])
    effect = AsyncMock(side_effect=RuntimeError("synthetic receipt failure")) if failure_stage == "write" else (
        AsyncMock(return_value=(True, "Операция приостановлена.")))
    monkeypatch.setattr(panel, "read_op", read)
    monkeypatch.setitem(controls.ACTIONS, "pause", effect)
    data = panel.PanelCb(v="a", k="pause.77.1;all", o=panel.owner_tag(42), d=1)
    await panel.panel_callback(cb, data, bot, pool)
    effect.assert_awaited_once_with(pool, 77, 42)
    assert read.await_count == (1 if failure_stage == "write" else 2)
    assert cb.answer.await_args.args == (
        "Не удалось подтвердить результат. Обновите экран и проверьте состояние перед повтором.",)
    assert cb.answer.await_args.kwargs["show_alert"] is True
    msg.edit_text.assert_not_awaited()
    bot.edit_message_text.assert_not_awaited()
