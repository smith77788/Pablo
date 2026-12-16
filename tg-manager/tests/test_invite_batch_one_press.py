"""Батч инвайта — одно нажатие, как в клиенте Telegram.

Владелец (16.12.2026): «Размер батча — это количество приглашённых за один
раз. Как будто я вручную выбираю 30 людей из списка и нажимаю одну кнопку
„пригласить“, и все, кого я выбрал, приглашаются в канал. Не должно быть
задержки между приглашением каждого пользователя из одного батча».

Было: пакетный запрос выключен флагом (и не больше 5 человек), по умолчанию
движок звал людей по одному, с паузой 2–4 с и интервалом предохранителя темпа
(20 с на «Обычном») между КАЖДЫМ человеком; поле батча в мини-аппе срезалось
до 20.

Стало: батч уходит одним запросом (до 100 человек в запросе, крупнее — кусками
подряд), интервал темпа — только между батчами, потолки часа и суток считают
людей. Поштучный путь (откат) тоже без пауз внутри батча.

Здесь настоящий клиентский `_call` с настоящей обёрткой предохранителя
(`account_manager._wrap_client_flood_floor`) и сжатые интервалы: интервал
1 с, таймаут действия 0,4 с.
"""
from __future__ import annotations

import asyncio
import time

import pytest

from services import account_gate
from services import account_manager as am
from services import mass_inviter_engine as mie
from services import mass_rollout
from services import pace_guard

AID = 917_402


class InviteToChannelRequest:
    """Имя класса — как у Telethon: предохранитель узнаёт вид по имени."""

    def __init__(self, channel=None, users=None):
        self.channel = channel
        self.users = list(users or [])


class AddChatUserRequest:
    def __init__(self, chat_id=None, user_id=None, fwd_limit=0):
        self.chat_id = chat_id
        self.user_id = user_id
        self.fwd_limit = fwd_limit


class Chat:
    """Обычный чат: имя класса как у Telethon."""

    def __init__(self, cid):
        self.id = cid


class _User:
    def __init__(self, ref):
        self.ref = ref
        self.id = abs(hash(str(ref))) % 10_000_000 + 1


class _Missing:
    def __init__(self, uid):
        self.user_id = uid


class _Res:
    def __init__(self, missing=()):
        self.missing_invitees = [_Missing(u) for u in missing]


def _err(name, **attrs):
    return type(name, (Exception,), attrs)()


class _Client:
    """Клиент, у которого `_call` обёрнут настоящим предохранителем темпа."""

    def __init__(self, *, missing_refs=(), fail_on_call=None):
        self.calls: list = []        # (время, имя запроса, люди)
        self._sender = object()
        self._missing_refs = set(missing_refs)
        self._fail_on_call = fail_on_call or {}

    async def _call(self, sender, request, *a, **k):
        name = type(request).__name__
        users = (list(request.users) if name == "InviteToChannelRequest"
                 else [request.user_id])
        self.calls.append((time.monotonic(), name, [u.ref for u in users]))
        exc = self._fail_on_call.get(len(self.calls))
        if exc is not None:
            raise exc
        return _Res([u.id for u in users if u.ref in self._missing_refs])

    def __call__(self, request):
        return self._call(self._sender, request)

    async def get_entity(self, ref):
        return _User(ref)

    async def disconnect(self):
        return None

    @property
    def invited(self):
        return [r for _, _, refs in self.calls for r in refs]


def _clear_windows():
    for store in (pace_guard._WINDOWS, pace_guard._NEXT_AT):
        for key in [k for k in list(store) if k[0] == AID]:
            store.pop(key, None)


@pytest.fixture
def paced(monkeypatch):
    lim = {"invite": {"min_interval_s": 1, "per_hour": 0, "per_day": 0}}
    monkeypatch.setattr(pace_guard, "limits_for_owner", lambda owner: lim)
    monkeypatch.setattr(pace_guard, "_owner_of", lambda aid: None, raising=False)
    monkeypatch.setattr(account_gate, "refusal", lambda aid, req: None)
    monkeypatch.setattr(mie, "_ACTION_TIMEOUT", 0.4)
    import telethon.tl.functions.channels as _ch
    import telethon.tl.functions.messages as _msg
    monkeypatch.setattr(_ch, "InviteToChannelRequest", InviteToChannelRequest,
                        raising=False)
    monkeypatch.setattr(_msg, "AddChatUserRequest", AddChatUserRequest, raising=False)
    monkeypatch.delenv("INVITE_BULK_API", raising=False)
    monkeypatch.delenv("INVITE_BULK_MAX_BATCH", raising=False)
    mass_rollout._reset_for_tests()
    _clear_windows()
    state = {"group": "GRP", "client": None, "lim": lim}

    def make(**kw):
        client = _Client(**kw)
        am._wrap_client_flood_floor(client, AID)
        state["client"] = client
        return client

    async def _connect(*a, **k):
        return state["client"]

    async def _group(c, ref, acc_id=None):
        return state["group"]

    monkeypatch.setattr(am, "connect_client", _connect)
    monkeypatch.setattr(mie, "_resolve_group_entity", _group)
    state["make"] = make
    yield state
    _clear_windows()
    mass_rollout._reset_for_tests()


def _invite(refs, bulk=None):
    async def run():
        return await mie.invite_batch("s", {"id": AID}, "@g", refs,
                                      pace_mult=1.0, bulk=bulk)
    return asyncio.run(run())


REFS30 = [f"@u{i}" for i in range(30)]


def test_batch_of_30_is_one_request_without_pauses(paced):
    c = paced["make"]()
    t = time.monotonic()
    res = _invite(REFS30)
    assert [n for _, n, _ in c.calls] == ["InviteToChannelRequest"], (
        f"батч обязан уйти одним запросом: {[(n, len(r)) for _, n, r in c.calls]}")
    assert c.invited == REFS30
    assert res["ok"] == 30 and res.get("bulk") is True, res
    assert not res.get("untried") and not res["errors"], res
    assert time.monotonic() - t < 1.0, "внутри батча не должно быть пауз"


def test_one_by_one_fallback_has_no_pauses_between_people(paced):
    """Откат на поштучный путь (выключатель/ошибка про одну цель) — тоже одно
    нажатие: интервал темпа 1 с и прежняя пауза 2–4 с между людьми не ждутся."""
    c = paced["make"]()
    t = time.monotonic()
    res = _invite(REFS30[:6], bulk=False)
    assert res["ok"] == 6 and c.invited == REFS30[:6], res
    assert "связь с Telegram оборвалась" not in " ".join(res["errors"])
    assert time.monotonic() - t < 1.0, "между людьми одного батча пауз быть не должно"


def test_interval_is_kept_between_batches(paced):
    c = paced["make"]()
    _invite(REFS30[:5])
    t = time.monotonic()
    res = _invite(REFS30[5:10])
    waited = time.monotonic() - t
    assert res["ok"] == 5, res
    assert waited >= 0.8, f"между батчами интервал темпа обязан выдерживаться: {waited:.2f}"
    assert len(c.calls) == 2


def test_big_batch_goes_in_chunks_back_to_back(paced, monkeypatch):
    monkeypatch.setenv("INVITE_BULK_MAX_BATCH", "10")
    c = paced["make"]()
    t = time.monotonic()
    res = _invite(REFS30[:25])
    assert [len(r) for _, _, r in c.calls] == [10, 10, 5]
    assert res["ok"] == 25 and c.invited == REFS30[:25]
    assert time.monotonic() - t < 1.0, "куски одного батча идут подряд"


def test_missing_invitees_reported_per_person(paced):
    c = paced["make"](missing_refs={"@u3", "@u7"})
    res = _invite(REFS30[:10])
    assert res["ok"] == 8 and res["failed"] == 2
    assert set(res["privacy_failed"]) == {"@u3", "@u7"}
    assert set(res["added"]) == set(REFS30[:10]) - {"@u3", "@u7"}
    assert len(c.calls) == 1


def test_flood_on_whole_batch_returns_everyone_to_queue(paced):
    paced["make"](fail_on_call={1: _err("PeerFloodError")})
    res = _invite(REFS30[:10])
    assert res["peer_flood"] is True and res["ok"] == 0
    assert res["untried"] == REFS30[:10], "флуд — отказ аккаунту, люди в очередь"


def test_flood_on_second_chunk_keeps_first_and_queues_tail(paced, monkeypatch):
    monkeypatch.setenv("INVITE_BULK_MAX_BATCH", "10")
    c = paced["make"](fail_on_call={2: _err("PeerFloodError")})
    res = _invite(REFS30[:25])
    assert res["ok"] == 10 and res["added"] == REFS30[:10]
    assert res["untried"] == REFS30[10:25]
    assert res["peer_flood"] is True
    assert len(c.calls) == 2, "после флуда дальше не шлём"


def test_link_loss_on_batch_queues_everyone_without_retrying_one_by_one(paced):
    """Обрыв связи на батче — не повод слать поштучно по мёртвому соединению."""
    c = paced["make"](fail_on_call={1: ConnectionError("disconnected")})
    res = _invite(REFS30[:10])
    assert res["ok"] == 0 and res["failed"] == 0
    assert res["untried"] == REFS30[:10]
    assert res["account_dead"] is False
    assert any("связь с Telegram оборвалась" in e for e in res["errors"])
    assert len(c.calls) == 1


def test_banned_inviter_on_second_chunk_keeps_first_and_stops(paced, monkeypatch):
    monkeypatch.setenv("INVITE_BULK_MAX_BATCH", "10")
    c = paced["make"](fail_on_call={2: _err("AuthKeyUnregisteredError")})
    res = _invite(REFS30[:25])
    assert res["ok"] == 10 and res["added"] == REFS30[:10]
    assert res["untried"] == REFS30[10:25]
    assert res["account_dead"] is True and res["account_dead_reason"] == "session"
    assert len(c.calls) == 2


def test_single_target_error_on_second_chunk_finishes_tail_one_by_one(paced, monkeypatch):
    monkeypatch.setenv("INVITE_BULK_MAX_BATCH", "10")
    c = paced["make"](fail_on_call={2: _err("InputUserDeactivatedError")})
    t = time.monotonic()
    res = _invite(REFS30[:15])
    assert res["ok"] == 15, res
    assert set(res["added"]) == set(REFS30[:15])
    assert sorted(len(r) for _, _, r in c.calls) == [1] * 5 + [5, 10]
    assert time.monotonic() - t < 1.0


def test_basic_chat_adds_one_by_one_without_pauses(paced):
    paced["group"] = Chat(555)
    c = paced["make"]()
    t = time.monotonic()
    res = _invite(REFS30[:5])
    assert [n for _, n, _ in c.calls] == ["AddChatUserRequest"] * 5
    assert res["ok"] == 5 and c.invited == REFS30[:5]
    assert time.monotonic() - t < 1.0


def test_pace_caps_count_people_and_never_stick_a_big_batch(paced):
    """Потолки часа и суток считают людей; батч крупнее потолка проходит на
    пустом окне (резать батч предохранитель не вправе) и ждёт на занятом."""
    paced["lim"]["invite"].update(per_hour=20, per_day=50)
    req = InviteToChannelRequest("GRP", [_User(r) for r in REFS30])
    assert pace_guard.kinds_of(req) == ["invite"] * 30
    wait, _why, _k = pace_guard.check(AID, req)
    assert wait == 0, "пустое окно: батч из 30 при потолке 20 в час проходит"
    pace_guard.note_sent(AID, ["invite"] * 30)
    pace_guard._NEXT_AT.pop((AID, "invite"), None)
    wait, why, _k = pace_guard.check(AID, req)
    assert wait > 0 and "в час" in why, why


def test_slot_skips_interval_only_inside_its_batch(paced):
    pace_guard.note_sent(AID, ["invite"])
    req = InviteToChannelRequest("GRP", [_User("@x")])
    assert pace_guard.check(AID, req)[0] > 0
    with pace_guard.batch_slot(AID, "invite"):
        assert pace_guard.check(AID, req)[0] == 0
    assert pace_guard.check(AID, req)[0] > 0, "вне батча интервал снова действует"


def test_phones_batch_is_one_request(paced, monkeypatch):
    class _Imported:
        def __init__(self, cid, uid):
            self.client_id = cid
            self.user_id = uid

    class _ImportRes:
        def __init__(self, users):
            self.users = users
            self.imported = [_Imported(i, u.id) for i, u in enumerate(users)]

    class ImportContactsRequest:
        def __init__(self, contacts=None):
            self.contacts = contacts or []

    class DeleteContactsRequest:
        def __init__(self, id=None):
            self.id = id

    import telethon.tl.functions.contacts as _ct
    monkeypatch.setattr(_ct, "ImportContactsRequest", ImportContactsRequest, raising=False)
    monkeypatch.setattr(_ct, "DeleteContactsRequest", DeleteContactsRequest, raising=False)
    phones = [f"+38050000{i:04d}" for i in range(8)]
    users = [_User(p) for p in phones]
    c = paced["make"]()
    _orig = c._call

    async def _call(sender, request, *a, **k):
        name = type(request).__name__
        if name == "ImportContactsRequest":
            return _ImportRes(users)
        if name == "DeleteContactsRequest":
            return None
        return await _orig(sender, request, *a, **k)

    c._call = _call
    am._wrap_client_flood_floor(c, AID)
    paced["lim"]["contacts"] = {"min_interval_s": 0, "per_hour": 0, "per_day": 0}

    async def run():
        return await mie.invite_by_phones("s", {"id": AID}, "@g", phones)

    res = asyncio.run(run())
    invites = [r for _, n, r in c.calls if n == "InviteToChannelRequest"]
    assert len(invites) == 1 and len(invites[0]) == 8, invites
    assert res["ok"] == 8 and sorted(res["invited_phones"]) == sorted(phones)


def test_miniapp_and_api_accept_batches_up_to_100():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    api = (root / "services/mini_app_api.py").read_text(encoding="utf-8")
    assert '_clamp(body.get("batch_size"), 1, 100, 5)' in api
    html = (root / "mini_app/index.html").read_text(encoding="utf-8")
    assert 'id="massInviteBatch" min="1" max="100"' in html
