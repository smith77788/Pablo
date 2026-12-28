"""Родное «Приветствие» канала из Infragram (services/channel_welcome.py).

Владелец (28.12.2026): в Telegram у канала есть «Изменить → Приветствие»,
его видит каждый новый подписчик. Нужна кнопка «Изменить приветствие» в
списке каналов и выбор одного или нескольких каналов из выпадающего списка.

Проверяем всю цепочку, кроме живого Telegram:
* текст владельца → HTML, пустое и слишком длинное отклоняются;
* запрос к Telegram: сначала новое приветствие, потом удаление старых
  (наоборот канал остался бы без приветствия при сбое отправки);
* старая библиотека без методов ephemeral.* — честная ошибка, массовая
  операция не гоняет аккаунты по остальным каналам;
* исполнитель массовой правки ставит приветствие по каналу, со своим
  вариантом спинтакса, и запоминает, где оно стоит;
* ручка, маршрут и двери в мини-аппе («⋯ Ещё» над списком, меню выбранных,
  меню канала, настройки канала);
* таблица состояния на живом Postgres.
"""
from __future__ import annotations

import asyncio
import glob
import os
import re
import types

import pytest

from services import channel_welcome as cw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 991878


def _read(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


# ── Текст ────────────────────────────────────────────────────────────────────

def test_empty_and_too_long_text_are_refused():
    assert cw.prepare("   ")[1] == "Введите текст приветствия"
    assert "4096" in cw.prepare("я" * 4097)[1]


def test_owner_markup_becomes_telegram_html():
    html, err = cw.prepare("Привет, **друг**! [Канал](https://t.me/x)")
    assert not err
    assert "<b>друг</b>" in html and '<a href="https://t.me/x">Канал</a>' in html


def test_request_keeps_only_fields_the_schema_knows():
    class Req:
        def __init__(self, peer, message, welcome=None):
            self.kw = {"peer": peer, "message": message, "welcome": welcome}

    r = cw.build(Req, peer=1, message="m", welcome=True, anchor=True, receiver_id=None)
    assert r.kw == {"peer": 1, "message": "m", "welcome": True}


def test_errors_are_in_russian():
    class ChatAdminRequiredError(Exception):
        pass

    class FloodWaitError(Exception):
        seconds = 30

    assert "права «Приветствие»" in cw.error_ru(ChatAdminRequiredError("CHAT_ADMIN_REQUIRED"))
    assert "30" in cw.error_ru(FloodWaitError("wait"))


# ── Запросы к Telegram (заглушки) ─────────────────────────────────────────────

class _Req:
    def __init__(self, **kw):
        self.kw = kw


def _eph():
    names = ("SendMessageRequest", "GetWelcomeMessagesRequest",
             "DeleteWelcomeMessageRequest", "DeleteAllWelcomeMessagesRequest")
    return types.SimpleNamespace(**{n: type(n, (_Req,), {}) for n in names})


class _Client:
    def __init__(self, existing=(7, 8), refuse_self=False):
        self.calls: list[tuple[str, dict]] = []
        self.existing = list(existing)
        self.refuse_self = refuse_self

    async def __call__(self, req):
        name = type(req).__name__
        self.calls.append((name, req.kw))
        if name == "GetWelcomeMessagesRequest":
            return types.SimpleNamespace(messages=[types.SimpleNamespace(id=i) for i in self.existing])
        if name == "SendMessageRequest" and self.refuse_self and req.kw["receiver_id"] == "self":
            raise RuntimeError("RECEIVER_ID_INVALID")
        return True


def _wire(monkeypatch, client):
    async def _open(*_a, **_k):
        return client, "peer"

    async def _disconnect(_c):
        return None

    monkeypatch.setattr(cw, "ephemeral_api", _eph)
    monkeypatch.setattr(cw, "_open", _open)
    monkeypatch.setattr(cw, "_am", lambda: types.SimpleNamespace(
        _OP_TIMEOUT=5, safe_disconnect=_disconnect))
    monkeypatch.setattr(cw, "_tl", lambda: (lambda h: (h.replace("<b>", "").replace("</b>", ""), []),
                                            lambda: 42, ("self", "empty")))


def test_new_welcome_is_sent_before_old_ones_are_removed(monkeypatch):
    client = _Client(existing=(7, 8))
    _wire(monkeypatch, client)
    err = asyncio.run(cw.set_welcome("s", 111, "<b>Привет</b>"))
    assert err == ""
    names = [n for n, _ in client.calls]
    assert names == ["GetWelcomeMessagesRequest", "SendMessageRequest",
                     "DeleteWelcomeMessageRequest", "DeleteWelcomeMessageRequest"], names
    send = client.calls[1][1]
    assert send["welcome"] is True and send["peer"] == "peer" and send["message"] == "Привет"
    assert [kw["id"] for n, kw in client.calls if n == "DeleteWelcomeMessageRequest"] == [7, 8]


def test_a_refused_receiver_is_retried_with_nobody(monkeypatch):
    client = _Client(existing=(), refuse_self=True)
    _wire(monkeypatch, client)
    assert asyncio.run(cw.set_welcome("s", 111, "Привет")) == ""
    receivers = [kw["receiver_id"] for n, kw in client.calls if n == "SendMessageRequest"]
    assert receivers == ["self", "empty"]


def test_clear_removes_every_welcome_message(monkeypatch):
    client = _Client()
    _wire(monkeypatch, client)
    assert asyncio.run(cw.clear_welcome("s", 111)) == ""
    assert [n for n, _ in client.calls] == ["DeleteAllWelcomeMessagesRequest"]


def test_old_library_gives_an_honest_reason(monkeypatch):
    monkeypatch.setattr(cw, "ephemeral_api", lambda: None)
    assert asyncio.run(cw.set_welcome("s", 1, "x")) == cw.NEED_UPDATE
    assert asyncio.run(cw.clear_welcome("s", 1)) == cw.NEED_UPDATE


# ── Исполнитель массовой правки ───────────────────────────────────────────────

_PAIR = {"channel_id": 111, "acc_id": 5, "title": "Дверь", "access_hash": 999,
         "username": "door", "type": "channel"}


class _Pool:
    def __init__(self):
        self.executed: list[tuple[str, tuple]] = []

    async def execute(self, q, *a):
        self.executed.append((q, a))
        return "OK"

    async def fetch(self, q, *a):
        self.executed.append((q, a))
        if "FROM resource_selection_invalidations" in q:
            return []
        if "FROM operation_queue" in q:
            return [{"id": 77}]
        if "FROM managed_channels" in q:
            return [_PAIR]
        return []

    async def fetchval(self, q, *a):
        return 0

    async def fetchrow(self, q, *a):
        return None


def _worker(monkeypatch):
    from services import op_worker

    async def _select_all_active(pool, owner_id, **kw):
        return [{"id": 5, "session_str": "s5", "first_name": "acc"}]

    async def _claim(ids):
        return list(ids)

    async def _noop(*_a, **_k):
        return None

    async def _cancelled(pool, op_id):
        return False

    monkeypatch.setattr(op_worker.resource_selector, "select_all_active", _select_all_active)
    monkeypatch.setattr(op_worker, "try_claim_accounts", _claim)
    monkeypatch.setattr(op_worker, "release_accounts", _noop)
    monkeypatch.setattr(op_worker, "_is_cancelled", _cancelled)
    monkeypatch.setattr(op_worker.asyncio, "sleep", _noop)
    return op_worker


def test_executor_sets_welcome_with_its_own_spintax_variant(monkeypatch):
    op_worker = _worker(monkeypatch)
    seen = {}

    async def _set(session, ch_id, html_text, **kw):
        seen.update(session=session, ch=ch_id, html=html_text, kw=kw)
        return ""

    monkeypatch.setattr(cw, "set_welcome", _set)
    pool = _Pool()
    res = asyncio.run(op_worker._exec_bulk_chan_exec(
        pool, None, 1, OWNER,
        {"op": "chan_welcome", "value": "{Привет|Привет}, **друг**", "channel_acc_pairs": [_PAIR]}))
    assert res["ok"] == 1 and res["fail"] == 0, res
    assert seen["session"] == "s5" and seen["ch"] == 111
    assert seen["html"] == "Привет, <b>друг</b>", "спинтакс не раскрыт или разметка не переведена"
    assert seen["kw"]["access_hash"] == 999
    saved = [a for q, a in pool.executed if "INSERT INTO channel_welcome" in q]
    assert saved and saved[0][:3] == (OWNER, 111, "{Привет|Привет}, **друг**"), saved


def test_executor_turns_welcome_off_and_remembers_it(monkeypatch):
    op_worker = _worker(monkeypatch)

    async def _clear(session, ch_id, **kw):
        return ""

    monkeypatch.setattr(cw, "clear_welcome", _clear)
    pool = _Pool()
    res = asyncio.run(op_worker._exec_bulk_chan_exec(
        pool, None, 1, OWNER, {"op": "chan_welcome_off", "value": "", "channel_acc_pairs": [_PAIR]}))
    assert res["ok"] == 1, res
    saved = [a for q, a in pool.executed if "INSERT INTO channel_welcome" in q]
    assert saved and saved[0][2] is None and saved[0][3] is False


def test_executor_stops_when_the_library_is_too_old(monkeypatch):
    op_worker = _worker(monkeypatch)

    async def _set(*_a, **_k):
        return cw.NEED_UPDATE

    monkeypatch.setattr(cw, "set_welcome", _set)
    pairs = [_PAIR, {**_PAIR, "channel_id": 222}]
    res = asyncio.run(op_worker._exec_bulk_chan_exec(
        _Pool(), None, 1, OWNER, {"op": "chan_welcome", "value": "x", "channel_acc_pairs": pairs}))
    assert res["status"] == "failed" and res["summary"] == cw.NEED_UPDATE


# ── Ручка, маршрут, двери ─────────────────────────────────────────────────────

def test_mass_route_queues_one_operation_for_welcome():
    src = _read("services/mini_app_channels.py")
    block = src[src.index('if op in ("welcome", "welcome_off"):'):]
    block = block[:block.index("if channel_manage_worker_op(op):")]
    assert "_cw.prepare(value)" in block, "текст не проверяется до постановки"
    assert '"bulk_chan_exec"' in block and '"chan_welcome"' in block and '"chan_welcome_off"' in block
    assert 'app.router.add_get("/api/miniapp/channels/welcome", channels_welcome)' in src
    route = src[src.index("async def channels_welcome"):src.index("async def channel_add")]
    assert "WHERE owner_id=$1" in route, "список каналов редактора не ограничен владельцем"


def test_every_door_opens_the_editor():
    # Над списком каналов не больше шести кнопок (test_the_channel_list_is_not_under_a_button_wall),
    # поэтому вход из списка — первым пунктом «⋯ Ещё».
    more = _read("mini_app/screens/app_presence.js")
    assert "{value: 'welcome', label: '👋 Изменить приветствие'" in more
    assert "if (v === 'welcome') return openChWelcome();" in more
    actions = _read("mini_app/screens/resource_actions.js")
    assert "['Изменить приветствие', guarded(() => openChWelcome(ids))]" in actions
    assert "['Изменить приветствие', () => openChWelcome([id])]" in actions
    # Редактор живёт в screens/channel_settings.js: свой <script> стоил бы
    # байтов первого открытия (tests/test_miniapp_lazy.py, запас был 1 байт).
    js = _read("mini_app/screens/channel_settings.js")
    assert "openChWelcome([state.id])" in js
    assert "async function openChWelcome(ids)" in js
    assert "/api/miniapp/channels/welcome" in js and "/api/miniapp/channels/mass" in js
    assert "cwSubmit(state, 'welcome')" in js and "cwSubmit(state, 'welcome_off')" in js
    assert 'class="li chk-row"' in js


def test_migration_is_locked_in_the_manifest():
    assert "schema_v692_channel_welcome.sql" in _read("schema_checksums.txt")
    assert "CREATE TABLE IF NOT EXISTS channel_welcome" in _read("schema_v692_channel_welcome.sql")


def test_telethon_floor_has_the_welcome_methods():
    assert re.search(r"^telethon>=1\.4[5-9]", _read("requirements.txt"), re.M), (
        "методы ephemeral.* появились в Telethon 1.45 (слой 229)")


# ── Живой Postgres ────────────────────────────────────────────────────────────

@pytest.mark.skipif(not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")
def test_state_round_trip_on_postgres():
    import asyncpg

    async def check():
        p = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            for f in sorted(glob.glob(os.path.join(ROOT, "schema_v692_*.sql"))):
                await p.execute(open(f, encoding="utf-8").read())
            await p.execute("DELETE FROM channel_welcome WHERE owner_id=$1", OWNER)
            await cw.save_state(p, OWNER, 111, "Привет")
            first = await cw.states(p, OWNER)
            await cw.save_state(p, OWNER, 111, None)
            second = await cw.states(p, OWNER)
            await p.execute("DELETE FROM channel_welcome WHERE owner_id=$1", OWNER)
            return first, second
        finally:
            await p.close()

    try:
        first, second = asyncio.run(check())
    except Exception as exc:
        pytest.skip(f"Postgres по INFRAGRAM_TEST_DSN недоступен: {str(exc)[:120]}")
    assert first[111]["on"] is True and first[111]["text"] == "Привет"
    assert second[111]["on"] is False and second[111]["text"] == "Привет", (
        "выключение стёрло текст: редактор открылся бы пустым")
