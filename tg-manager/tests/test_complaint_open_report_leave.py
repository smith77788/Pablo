"""Жалоба аккаунтом флота идёт путём человека: открыть → пожаловаться → уйти.

Жалоба владельца: выбранный аккаунт не вступал в канал/чат, не открывал бота,
не выбирал из ресурса сообщения для жалобы и не жаловался перед уходом. Тест
сторожит порядок шагов reporter_engine.report_resource на каждом типе ресурса:
  * канал/супергруппа — JoinChannel → messages.report по сообщениям ресурса →
    account.reportPeer → LeaveChannel;
  * бот — /start (если диалога нет) → жалоба на сообщения бота (не на свой
    /start) → reportPeer → Block;
  * пользователь — жалоба → Block;
  * админ/создатель — не уходим;
  * при неудачной жалобе всё равно уходим.
"""
from __future__ import annotations

import pytest

from services import reporter_engine as rep


# ── Фейковые TL-запросы: имя класса = имя шага в журнале клиента ─────────────
class _Req:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def _req(name):
    return type(name, (_Req,), {})


JoinChannelRequest = _req("JoinChannelRequest")
LeaveChannelRequest = _req("LeaveChannelRequest")
BlockRequest = _req("BlockRequest")
ReportPeerRequest = _req("ReportPeerRequest")
ReportRequest = _req("ReportRequest")
DeleteChatUserRequest = _req("DeleteChatUserRequest")


class Channel:
    def __init__(self, id=100, left=True, megagroup=False, creator=False):
        self.id, self.left, self.megagroup, self.creator = id, left, megagroup, creator
        self.broadcast = not megagroup
        self.admin_rights = None


class User:
    def __init__(self, id=200, bot=False):
        self.id, self.bot = id, bot


class _Msg:
    def __init__(self, id, out=False, action=None):
        self.id, self.out, self.action = id, out, action


class _Client:
    def __init__(self, entity, history, report_fails=False):
        self.entity = entity
        self.history = list(history)
        self.report_fails = report_fails
        self.calls: list[str] = []
        self.report_ids = None

    async def connect(self):
        return True

    async def disconnect(self):
        self.calls.append("disconnect")

    async def get_entity(self, ref):
        return self.entity

    async def get_input_entity(self, ref):
        return self.entity

    async def get_messages(self, entity, limit=1):
        return self.history[:limit]

    async def send_message(self, entity, text):
        self.calls.append(f"send:{text}")
        # бот ответил на /start
        self.history = [_Msg(11), _Msg(10, out=True)] + self.history
        return _Msg(10, out=True)

    async def __call__(self, req):
        name = type(req).__name__
        self.calls.append(name)
        if name in ("ReportRequest", "ReportPeerRequest") and self.report_fails:
            raise RuntimeError("PEER_ID_INVALID")
        if name == "ReportRequest":
            self.report_ids = list(req.id)
            return object()  # ReportResultReported — без полей
        if name == "JoinChannelRequest":
            return type("Upd", (), {"chats": []})()
        return True


@pytest.fixture
def install(monkeypatch):
    import services.account_manager as am
    import telethon.tl.functions.account as f_acc
    import telethon.tl.functions.channels as f_ch
    import telethon.tl.functions.contacts as f_ct
    import telethon.tl.functions.messages as f_msg

    for mod, name, val in (
        (f_ch, "JoinChannelRequest", JoinChannelRequest),
        (f_ch, "LeaveChannelRequest", LeaveChannelRequest),
        (f_ct, "BlockRequest", BlockRequest),
        (f_acc, "ReportPeerRequest", ReportPeerRequest),
        (f_msg, "ReportRequest", ReportRequest),
        (f_msg, "DeleteChatUserRequest", DeleteChatUserRequest),
    ):
        monkeypatch.setattr(mod, name, val, raising=False)

    async def _fast_sleep(_s):
        return None
    monkeypatch.setattr(rep.asyncio, "sleep", _fast_sleep, raising=False)

    def _do(client):
        monkeypatch.setattr(am, "_make_client", lambda *a, **k: client, raising=False)
        return client
    return _do


async def test_channel_join_report_messages_then_leave(install):
    c = install(_Client(Channel(), [_Msg(5), _Msg(4, action="pin"), _Msg(3)]))
    res = await rep.report_resource("s", {"id": 1}, "@bad_channel", "drugs", "txt")
    assert res["ok"] is True, res
    assert res["kind"] == "channel"
    assert res["joined"] and res["left"]
    assert res["msgs_reported"] == 2 and res["peer_reported"]
    assert c.report_ids == [5, 3]  # служебное сообщение не берём
    order = [x for x in c.calls if x != "disconnect"]
    assert order == ["JoinChannelRequest", "ReportRequest",
                     "ReportPeerRequest", "LeaveChannelRequest"], order


async def test_bot_start_report_bot_messages_then_block(install):
    c = install(_Client(User(bot=True), []))
    res = await rep.report_resource("s", {"id": 1}, "@bad_bot", "fake")
    assert res["ok"] is True, res
    assert res["kind"] == "bot" and res["started_bot"] and res["blocked"]
    assert c.report_ids == [11]  # сообщение бота, а не наш /start
    order = [x for x in c.calls if x != "disconnect"]
    assert order == ["send:/start", "ReportRequest", "ReportPeerRequest",
                     "BlockRequest"], order


async def test_user_is_reported_and_blocked(install):
    c = install(_Client(User(), [_Msg(7)]))
    res = await rep.report_resource("s", {"id": 1}, "@scammer", "fake")
    assert res["ok"] and res["blocked"] and res["kind"] == "user"
    assert "send:/start" not in c.calls


async def test_explicit_msg_ids_win_over_autopick(install):
    c = install(_Client(Channel(megagroup=True), [_Msg(5)]))
    res = await rep.report_resource("s", {"id": 1}, "@chat", "spam", msg_ids=[42])
    assert res["ok"] and res["kind"] == "group" and res["left"]
    assert c.report_ids == [42]


async def test_admin_does_not_leave_own_channel(install):
    c = install(_Client(Channel(left=False, creator=True), [_Msg(1)]))
    res = await rep.report_resource("s", {"id": 1}, "@mine", "spam")
    assert res["ok"]
    assert "LeaveChannelRequest" not in c.calls
    assert "JoinChannelRequest" not in c.calls  # уже участник


async def test_failed_report_still_leaves(install):
    c = install(_Client(Channel(), [_Msg(1)], report_fails=True))
    res = await rep.report_resource("s", {"id": 1}, "@bad", "spam")
    assert res["ok"] is False and res["error"]
    assert "LeaveChannelRequest" in c.calls
    assert c.calls[-1] == "disconnect"


def test_mass_report_executor_uses_full_flow():
    import inspect

    from services import op_worker
    src = inspect.getsource(op_worker._exec_mass_report)
    assert "rep.report_resource(" in src
    assert "rep.report_peer(" not in src
