"""Предохранитель темпа не ломает остальные массовые операции.

После инвайта владелец попросил пройти по всем массовым операциям: такие
же «обрывы связи» и одно действие вместо пачки могли быть и там. Нашлось два
места, где очередь предохранителя (services/pace_guard) съедала таймаут
вызывающего, и он читал это как «соединение не отвечает».

1. Сообщение боту считалось личкой человеку (вид «dm», интервал 25 с).
   Залп /start боту (буст запусков, `send_bot_start_rhythm`) держит на каждый
   /start 2 с: второй /start ждал очередь 25 с и падал «send /start > 2s —
   соединение не отвечает». То же «Открыть бота» перед жалобой (12 с).
   Боты — не люди и не рассылка: сообщение им вид «dm» не несёт. Ботом
   аккаунт узнаёт по флагу `bot` у пользователя в ответе Telegram.

2. Жалоба по приватной ссылке вступает в группу (`ImportChatInvite`, вид
   «join», интервал 30 с) под таймаутом 12 с: очередь съедала таймаут, и
   ссылка «не открывалась». Теперь очередь выжидается до таймаута
   (`account_manager.pace_turn`), как в инвайте.

Здесь настоящий клиентский `_call` с настоящей обёрткой предохранителя
(`_wrap_client_flood_floor`) и сжатые интервалы.
"""
from __future__ import annotations

import asyncio
import time

import pytest

from services import account_gate
from services import account_manager as am
from services import pace_guard
from services import report_target

AID = 917_402
BOT_ID = 5_550_001
PERSON_ID = 5_550_002


# Имена классов — как у Telethon: предохранитель узнаёт вид по имени.
class User:
    def __init__(self, uid, bot):
        self.id = uid
        self.bot = bot


class InputPeerUser:
    def __init__(self, user_id):
        self.user_id = user_id


class ResolveUsernameRequest:
    def __init__(self, username):
        self.username = username


class SendMessageRequest:
    def __init__(self, peer, message):
        self.peer = peer
        self.message = message


class ImportChatInviteRequest:
    def __init__(self, hash):
        self.hash = hash


class CheckChatInviteRequest:
    def __init__(self, hash):
        self.hash = hash


class _Resolved:
    def __init__(self, user):
        self.users = [user]
        self.chats = []


class _Chat:
    id = 777
    access_hash = 1


class _Joined:
    chats = [_Chat()]


class _Preview:
    """ChatInvite — превью для не-участника: без .chat."""
    expires = 0


class _PacedClient:
    """Клиент, у которого `_call` обёрнут настоящим предохранителем темпа."""

    def __init__(self, users):
        self.users = users
        self.sent: list = []
        self.joined = 0
        self._sender = object()

    async def _call(self, sender, request, *a, **k):
        name = type(request).__name__
        if name == "ResolveUsernameRequest":
            return _Resolved(self.users[request.username])
        if name == "SendMessageRequest":
            self.sent.append(request.message)
            return None
        if name == "ImportChatInviteRequest":
            self.joined += 1
            return _Joined()
        if name == "CheckChatInviteRequest":
            return _Preview()
        return None

    def __call__(self, request):
        return self._call(self._sender, request)

    async def get_entity(self, ref):
        if isinstance(ref, str):
            res = await self(ResolveUsernameRequest(ref))
            return res.users[0]
        return ref

    async def send_message(self, entity, text):
        return await self(SendMessageRequest(InputPeerUser(entity.id), text))

    async def disconnect(self):
        return None


@pytest.fixture
def paced(monkeypatch):
    lim = {
        "dm": {"min_interval_s": 5, "per_hour": 0, "per_day": 0},
        "join": {"min_interval_s": 1, "per_hour": 0, "per_day": 0},
    }
    monkeypatch.setattr(pace_guard, "limits_for_owner", lambda owner: lim)
    monkeypatch.setattr(pace_guard, "_owner_of", lambda aid: None, raising=False)
    monkeypatch.setattr(account_gate, "refusal", lambda aid, req: None)
    monkeypatch.setattr(account_gate, "in_operation", lambda: True)
    import telethon.tl.functions.messages as _msgs
    monkeypatch.setattr(_msgs, "ImportChatInviteRequest", ImportChatInviteRequest,
                        raising=False)
    monkeypatch.setattr(_msgs, "CheckChatInviteRequest", CheckChatInviteRequest,
                        raising=False)
    for store in (pace_guard._WINDOWS, pace_guard._NEXT_AT):
        for key in [k for k in list(store) if k[0] == AID]:
            store.pop(key, None)
    _bots = getattr(pace_guard, "_BOT_IDS", set())
    _bots.discard(BOT_ID)
    _bots.discard(PERSON_ID)

    client = _PacedClient({"boostbot": User(BOT_ID, True),
                           "someone": User(PERSON_ID, False)})
    am._wrap_client_flood_floor(client, AID)
    monkeypatch.setattr(am, "_make_client", lambda *a, **k: client)

    async def _connect(*a, **k):
        return None

    monkeypatch.setattr(am, "_connect_and_track", _connect)
    yield client
    _bots.discard(BOT_ID)
    _bots.discard(PERSON_ID)


def test_start_burst_to_bot_is_not_paced_as_dm(paced):
    """4 × /start боту залпом: все уходят, ни одного «соединение не отвечает»."""
    t0 = time.monotonic()
    out = asyncio.run(am.send_bot_start_rhythm("s", "@boostbot", count=4,
                                               _acc={"id": AID}))
    took = time.monotonic() - t0
    assert out.get("ok") == 4, f"/start боту ждал очередь лички: {out}"
    assert not out.get("error"), out
    assert paced.sent == ["/start"] * 4
    assert took < 2.0, f"залп /start шёл {took:.1f} с"


def test_bot_from_reply_is_remembered_person_is_not():
    pace_guard._BOT_IDS.discard(BOT_ID)
    pace_guard._BOT_IDS.discard(PERSON_ID)
    try:
        pace_guard.note_bots(_Resolved(User(BOT_ID, True)))
        pace_guard.note_bots([User(PERSON_ID, False)])
        to_bot = SendMessageRequest(InputPeerUser(BOT_ID), "/start")
        to_person = SendMessageRequest(InputPeerUser(PERSON_ID), "привет")
        assert pace_guard.kinds_of(to_bot) == []
        assert pace_guard.kinds_of(to_person) == ["dm"]
    finally:
        pace_guard._BOT_IDS.discard(BOT_ID)
        pace_guard._BOT_IDS.discard(PERSON_ID)


def test_message_to_person_still_waits_its_dm_turn(paced):
    """Люди по-прежнему под интервалом лички: второе сообщение ждёт."""
    async def run():
        ent = await paced.get_entity("someone")
        await paced.send_message(ent, "раз")
        wait, why, kinds = pace_guard.check(
            AID, SendMessageRequest(InputPeerUser(PERSON_ID), "два"),
            in_operation=True, to_a_person=account_gate._to_a_person)
        return wait, kinds

    wait, kinds = asyncio.run(run())
    assert kinds == ["dm"]
    assert wait > 3.0


def test_report_join_by_private_link_waits_turn_before_timeout(paced):
    """Вступление по ссылке в жалобе ждёт очередь, а не падает по таймауту."""
    pace_guard.note_sent(AID, ["join"])  # только что вступали

    async def run():
        return await report_target.resolve_invite_entity(
            paced, "HASHabc", timeout=0.4)

    entity, joined = asyncio.run(run())
    assert joined is True
    assert paced.joined == 1
    assert getattr(entity, "id", None) == 777
