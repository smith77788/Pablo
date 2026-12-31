"""Двойник клиента Telegram для сквозных сценариев (ROADMAP R5).

Подменяет то, что account_manager берёт из telethon: TelegramClient,
StringSession, запросы `functions.*`/`telethon.tl.functions.*` и типы
`types.*`/`telethon.tl.types.*`. Код продукта идёт своим путём целиком —
_make_client, общий держатель подключения, разбор ошибок — и упирается в
двойник только там, где ушёл бы в сеть.

Ошибки Telegram — те же классы-исключения по имени, что видит код продукта
(`telethon.errors.FloodWaitError` и т. п. из заглушки conftest), поэтому
`except FloodWaitError` в продукте ловит то, что бросает двойник.

Только синтетика: аккаунты, номера и строки сессий придуманы тестом, сети нет.

    double = TelegramDouble.install()
    acc = double.account(phone="+79990000001")
    acc.fail("connect", "AuthKeyDuplicatedError")
    acc.fail("UpdateProfileRequest", "FloodWaitError", seconds=30, times=1)
    ...
    double.uninstall()
"""
from __future__ import annotations

import asyncio
import base64
import itertools
import random
import struct
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

_real_sleep = asyncio.sleep  # тест может ускорить asyncio.sleep; подвисание — настоящее
_TL_TYPES: dict[str, type] = {}
_TL_REQUESTS: dict[str, type] = {}


# Порядок позиционных аргументов запросов, как в Telethon (продукт иногда
# передаёт их без имён).
_POSITIONAL = {
    "GetParticipantsRequest": ("channel", "filter", "offset", "limit", "hash"),
    "GetParticipantRequest": ("channel", "participant"),
    "InviteToChannelRequest": ("channel", "users"),
    "JoinChannelRequest": ("channel",),
    "LeaveChannelRequest": ("channel",),
}


class TLObject:
    """Объект Telegram в двойнике: атрибуты из конструктора, отсутствующие — None."""

    def __init__(self, *args, **kwargs):
        self._args = args
        for k, v in kwargs.items():
            setattr(self, k, v)

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return None

    def to_dict(self):
        return {k: v for k, v in self.__dict__.items() if not k.startswith("_")}

    def __repr__(self):
        return f"{type(self).__name__}({self.to_dict()})"


class TLRequest(TLObject):
    """Запрос `client(SomeRequest(...))`; имя класса — как в telethon."""


def tl_type(name: str) -> type:
    cls = _TL_TYPES.get(name)
    if cls is None:
        cls = _TL_TYPES[name] = type(name, (TLObject,), {})
    return cls


def tl_request(name: str) -> type:
    cls = _TL_REQUESTS.get(name)
    if cls is None:
        cls = _TL_REQUESTS[name] = type(name, (TLRequest,), {})
    return cls


class _Namespace:
    """`functions.account.UpdateProfileRequest`, `types.InputPeerSelf` …"""

    def __init__(self, kind: str):
        self._kind = kind

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        if name[:1].isupper():
            return tl_request(name) if self._kind == "functions" else tl_type(name)
        return _Namespace(self._kind)


def telethon_error(name: str, **attrs) -> Exception:
    """Экземпляр ошибки Telegram того же класса, что ловит код продукта."""
    errors = sys.modules.get("telethon.errors")
    if errors is None:
        import telethon.errors as errors  # noqa: F811 — заглушка conftest
    exc = getattr(errors, name)()
    for k, v in attrs.items():
        setattr(exc, k, v)
    if name == "FloodWaitError" and "seconds" not in attrs:
        exc.seconds = 30
    exc.args = (f"{name} (двойник)",)
    return exc


@dataclass
class _Failure:
    error: str | None
    attrs: dict
    times: int | None  # None — всегда
    after: int = 0     # сколько вызовов пропустить успешными до первого отказа


@dataclass
class FakeAccount:
    session: str
    user_id: int
    phone: str
    first_name: str = "Тест"
    last_name: str = ""
    username: str | None = None
    about: str = ""
    authorized: bool = True
    failures: dict[str, list[_Failure]] = field(default_factory=dict)
    calls: list[tuple[str, dict]] = field(default_factory=list)
    connects: int = 0
    holds: dict[str, list["Hold"]] = field(default_factory=dict)
    lost_answers: dict[str, int] = field(default_factory=dict)

    def fail(self, what: str, error: str | None, *, times: int | None = None, after: int = 0,
             **attrs) -> "FakeAccount":
        """`what` — метод клиента (connect, get_me, send_message…) или имя запроса.
        error=None и what='connect' — подвисание до тайм-аута вызывающего.
        after=N — первые N таких вызовов проходят, отказ начинается с N+1-го."""
        self.failures.setdefault(what, []).append(_Failure(error, attrs, times, after))
        return self

    def lose_answer(self, what: str, times: int = 1) -> "FakeAccount":
        """Сервер запрос выполнит, а клиент получит обрыв вместо ответа."""
        self.lost_answers[what] = times
        return self

    def hold(self, what: str) -> "Hold":
        """Остановить вызов `what` у этого аккаунта, пока тест не отпустит:
        тест успевает нажать паузу или «перезапустить исполнитель» посреди шага."""
        h = Hold()
        self.holds.setdefault(what, []).append(h)
        return h

    def _maybe_fail(self, what: str):
        for f in self.failures.get(what, []):
            if f.times is not None and f.times <= 0:
                continue
            if f.after > 0:
                f.after -= 1
                continue
            if f.times is not None:
                f.times -= 1
            return f
        return None

    def user(self):
        return tl_type("User")(id=self.user_id, phone=self.phone.lstrip("+"),
                               first_name=self.first_name, last_name=self.last_name,
                               username=self.username, bot=False, is_self=True)


class Hold:
    def __init__(self):
        self.reached = asyncio.Event()
        self._go = asyncio.Event()
        self.used = False

    def release(self):
        self._go.set()

    async def wait_reached(self, timeout: float = 30.0):
        await asyncio.wait_for(self.reached.wait(), timeout)


class FakeStringSession:
    def __init__(self, string: str = ""):
        self._string = string or ""
        self.dc_id = 2
        self.server_address = "149.154.167.51"
        self.port = 443
        self.auth_key = TLObject(key=b"\0" * 256)

    def save(self) -> str:
        return self._string

    def set_dc(self, dc_id, server_address, port):
        self.dc_id, self.server_address, self.port = dc_id, server_address, port

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return None


class FakeTelegramClient:
    """То, что продукт вызывает у TelegramClient."""

    double: "TelegramDouble"  # ставится при установке

    def __init__(self, session=None, api_id=None, api_hash=None, **kwargs):
        if not isinstance(session, FakeStringSession):
            session = FakeStringSession(str(session or ""))
        self.session = session
        self.api_id = api_id
        self.kwargs = kwargs
        self._connected = False
        self.flood_sleep_threshold = kwargs.get("flood_sleep_threshold", 0)
        self.double.clients.append(self)

    # ── подключение ────────────────────────────────────────────────────────
    @property
    def _acc(self) -> FakeAccount | None:
        return self.double.accounts.get(self.session.save())

    async def _gate(self, what: str):
        acc = self._acc
        if acc is None:
            raise telethon_error("AuthKeyUnregisteredError")
        for h in acc.holds.get(what, []):
            if not h.used:
                h.used = True
                h.reached.set()
                await h._go.wait()
                break
        f = acc._maybe_fail(what)
        if f is None:
            return acc
        if f.error is None:
            await _real_sleep(3600)  # подвисание: снимет только тайм-аут вызывающего
        if f.error in ("TimeoutError", "ConnectionError", "OSError"):
            raise {"TimeoutError": asyncio.TimeoutError, "ConnectionError": ConnectionError,
                   "OSError": OSError}[f.error]("двойник: сеть")
        raise telethon_error(f.error, **f.attrs)

    async def connect(self):
        acc = self._acc
        if acc is not None:
            acc.connects += 1
        await self._gate("connect")
        self._connected = True

    async def start(self, *a, **k):
        await self.connect()
        return self

    def is_connected(self) -> bool:
        return self._connected

    async def disconnect(self):
        self._connected = False

    @property
    def disconnected(self):
        fut = asyncio.get_event_loop().create_future()
        fut.set_result(None)
        return fut

    async def is_user_authorized(self) -> bool:
        acc = await self._gate("is_user_authorized")
        return acc.authorized

    async def get_me(self, input_peer: bool = False):
        acc = await self._gate("get_me")
        if not acc.authorized:
            return None
        acc.calls.append(("get_me", {}))
        return acc.user()

    # ── запросы ────────────────────────────────────────────────────────────
    async def __call__(self, request, *a, **k):
        name = type(request).__name__
        acc = await self._gate(name)
        params = request.to_dict() if isinstance(request, TLObject) else {}
        # Позиционные аргументы запроса — под их именами в Telethon.
        for key, value in zip(_POSITIONAL.get(name, ()), getattr(request, "_args", ()) or ()):
            params.setdefault(key, value)
        acc.calls.append((name, params))
        handler = getattr(self.double, f"_on_{name}", None)
        if handler is not None:
            res = handler(acc, params)
            if acc.lost_answers.get(name, 0) > 0:
                acc.lost_answers[name] -= 1
                raise asyncio.TimeoutError("двойник: сервер выполнил, ответ потерян")
            return res
        return tl_type("Updates")(updates=[], users=[], chats=[])

    async def get_entity(self, entity):
        acc = await self._gate("get_entity")
        acc.calls.append(("get_entity", {"entity": entity}))
        return self.double.resolve(entity)

    async def get_input_entity(self, entity):
        return await self.get_entity(entity)

    async def get_dialogs(self, *a, **k):
        acc = await self._gate("get_dialogs")
        acc.calls.append(("get_dialogs", dict(k)))
        # Диалоги — чаты и каналы, где аккаунт состоит.
        out = []
        for ch_id, members in self.double.members.items():
            ch = self.double.entities.get(ch_id)
            if ch is None or acc.user_id not in members:
                continue
            out.append(tl_type("Dialog")(
                id=-1000000000000 - ch.id, entity=ch, name=ch.title, title=ch.title,
                is_user=False, is_group=bool(ch.megagroup), is_channel=True,
                unread_count=1, archived=False, pinned=False))
        for peer in self.double.private.get(acc.user_id, []):
            out.append(tl_type("Dialog")(
                id=peer.id, entity=peer, name=peer.first_name, title=peer.first_name,
                is_user=True, is_group=False, is_channel=False,
                unread_count=1, archived=False, pinned=False))
        return out

    async def iter_dialogs(self, *a, **k):
        """Те же диалоги, что get_dialogs, но перебором (как в Telethon)."""
        for d in await self.get_dialogs(*a, **k):
            yield d

    async def delete_dialog(self, entity, *a, **kwargs):
        """Выход из чата с удалением диалога: аккаунт больше не участник."""
        acc = await self._gate("delete_dialog")
        acc.calls.append(("delete_dialog", {"entity": entity, **kwargs}))
        ent = getattr(entity, "entity", entity)  # Dialog или сам чат
        if isinstance(ent, int) and ent < -1000000000000:
            ent = -ent - 1000000000000
        try:
            ent = self.double.resolve(ent)
        except ValueError:
            return
        peers = self.double.private.get(acc.user_id, [])
        if ent in peers:  # личный диалог: исчезает из списка аккаунта
            peers.remove(ent)
            return
        members = self.double.members.get(int(getattr(ent, "id", 0) or 0))
        if members is not None and acc.user_id in members:
            members.remove(acc.user_id)

    async def get_messages(self, entity, *a, limit=None, **kwargs):
        """Последние сообщения канала, новые первыми (как в Telethon)."""
        acc = await self._gate("get_messages")
        acc.calls.append(("get_messages", {"entity": entity, "limit": limit, **kwargs}))
        cid = getattr(entity, "channel_id", None) or getattr(entity, "id", None)
        msgs = list(reversed(self.double.posts.get(int(cid or 0), [])))
        return msgs[:limit] if limit else msgs

    async def send_read_acknowledge(self, entity, *a, **kwargs):
        acc = await self._gate("send_read_acknowledge")
        acc.calls.append(("send_read_acknowledge", {"entity": entity, **kwargs}))
        return True

    async def send_message(self, entity, message="", **kwargs):
        acc = await self._gate("send_message")
        acc.calls.append(("send_message", {"entity": entity, "message": message, **kwargs}))
        return tl_type("Message")(id=next(self.double._ids), message=message)

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        double = self.double

        async def _unknown(*a, **k):
            double.unknown.append(name)
            acc = await self._gate(name)
            acc.calls.append((name, {"args": a, **k}))
            return None
        return _unknown


class TelegramDouble:
    """Подмена telethon в процессе теста. Один экземпляр на тест."""

    _installed: "TelegramDouble | None" = None

    def __init__(self):
        self.accounts: dict[str, FakeAccount] = {}
        self.entities: dict[Any, Any] = {}
        self.clients: list[FakeTelegramClient] = []
        self.unknown: list[str] = []
        self.created_channels: list[Any] = []
        self._ids = itertools.count(1000)
        self._user_ids = itertools.count(7_700_000_001)
        self._saved: list[tuple[Any, str, Any]] = []
        self._finder = None
        # Приглашения: кто в каком чате (по порядку добавления) и кого
        # Telegram не добавляет из-за приватности.
        self.members: dict[int, list[int]] = {}
        self.privacy: set[int] = set()
        # Личные переписки: user_id аккаунта → собеседники (диалоги-ЛС).
        self.private: dict[int, list[Any]] = {}
        # Посты каналов: id канала → сообщения по порядку (последнее — новое),
        # и что закреплено в каком канале.
        self.posts: dict[int, list[Any]] = {}
        self.pinned: dict[int, int] = {}
        # Часы Telegram, даты вступлений и журнал действий чата.
        self.clock = lambda: datetime.now(timezone.utc)
        self.joined: dict[tuple[int, int], datetime] = {}
        self.admin_log: dict[int, list[Any]] = {}

    # ── аккаунты и сущности ───────────────────────────────────────────────
    def account(self, phone: str, **kw) -> FakeAccount:
        # Настоящий формат StringSession Telethon v1: dc ‖ IPv4 ‖ порт ‖ ключ
        # 256 байт, URL-безопасный base64. Ключ — псевдослучайный от номера:
        # строка воспроизводима, а выгрузка tdata разбирает её как настоящую.
        rnd = random.Random(f"double:{phone}")
        raw = struct.pack(">B4sH256s", 2, bytes([149, 154, 167, 51]), 443,
                          bytes(rnd.getrandbits(8) for _ in range(256)))
        session = "1" + base64.urlsafe_b64encode(raw).decode("ascii")
        acc = FakeAccount(session=session, user_id=next(self._user_ids), phone=phone, **kw)
        self.accounts[session] = acc
        return acc

    def by_phone(self, phone: str) -> FakeAccount:
        return next(a for a in self.accounts.values() if a.phone == phone)

    def channel(self, username: str, *, title: str = "Канал", megagroup: bool = False) -> Any:
        ch = tl_type("Channel")(id=next(self._ids), username=username.lstrip("@"),
                                title=title, broadcast=not megagroup, megagroup=megagroup,
                                access_hash=1)
        self.entities[username.lstrip("@").lower()] = ch
        self.entities[ch.id] = ch
        self.members.setdefault(ch.id, [])
        return ch

    def person(self, username: str, *, privacy: bool = False) -> Any:
        """Синтетический человек, которого можно пригласить. privacy=True —
        Telegram не добавит его (настройки приватности): придёт в missing_invitees."""
        u = tl_type("User")(id=next(self._user_ids), username=username.lstrip("@"),
                            first_name=username.lstrip("@"), bot=False, access_hash=1)
        self.entities[username.lstrip("@").lower()] = u
        self.entities[u.id] = u
        if privacy:
            self.privacy.add(u.id)
        return u

    def resolve(self, entity):
        if isinstance(entity, TLObject):
            return entity
        key = entity.lstrip("@").lower() if isinstance(entity, str) else entity
        if key in self.entities:
            return self.entities[key]
        raise ValueError(f'No user has "{entity}" as username')

    # ── обработчики запросов ──────────────────────────────────────────────
    def _on_UpdateProfileRequest(self, acc: FakeAccount, p: dict):
        for k in ("first_name", "last_name", "about"):
            if p.get(k) is not None:
                setattr(acc, k, p[k])
        return acc.user()

    def _on_UpdatePinnedMessageRequest(self, acc: FakeAccount, p: dict):
        peer = p.get("peer")
        cid = int(getattr(peer, "channel_id", None) or getattr(peer, "id", 0) or 0)
        self.pinned[cid] = int(p.get("id") or 0)
        return tl_type("Updates")(updates=[], users=[], chats=[])

    def _on_CreateChannelRequest(self, acc: FakeAccount, p: dict):
        ch = tl_type("Channel")(id=next(self._ids), access_hash=next(self._ids),
                                title=p.get("title"), about=p.get("about"), username=None,
                                broadcast=bool(p.get("broadcast")), megagroup=bool(p.get("megagroup")),
                                creator=True, owner_session=acc.session)
        self.entities[ch.id] = ch
        self.created_channels.append(ch)
        return tl_type("Updates")(updates=[], users=[], chats=[ch])

    def _on_InviteToChannelRequest(self, acc: FakeAccount, p: dict):
        """Как Telegram с 2024 года: один запрос на весь батч; кого добавить
        нельзя (приватность) — в missing_invitees, остальные добавлены. Уже
        состоящий в чате не добавляется второй раз и не считается отказом."""
        ch = p.get("channel")
        # Продукт может передать и сам канал, и его InputChannel из кэша.
        ch_id = getattr(ch, "id", None) or getattr(ch, "channel_id", None)
        members = self.members.setdefault(int(ch_id or 0), [])
        missing = []
        for u in p.get("users") or []:
            uid = int(getattr(u, "id", 0) or 0)
            if uid in self.privacy:
                missing.append(tl_type("MissingInvitee")(user_id=uid, premium_would_allow_invite=False,
                                                         premium_required_for_pm=False))
            elif uid not in members:
                members.append(uid)
                self.joined[(int(ch_id or 0), uid)] = self.clock()
                self.admin_log.setdefault(int(ch_id or 0), []).append(tl_type("ChannelAdminLogEvent")(
                    date=self.clock(), user_id=acc.user_id,
                    action=tl_type("ChannelAdminLogEventActionParticipantInvite")(
                        participant=tl_type("ChannelParticipant")(user_id=uid))))
        return tl_type("InvitedUsers")(updates=tl_type("Updates")(updates=[], users=[], chats=[ch], date=self.clock()),
                                       missing_invitees=missing)

    def leave(self, ch, person) -> None:
        """Человек сам вышел из чата."""
        self.members[ch.id].remove(person.id)

    def _on_GetParticipantRequest(self, acc: FakeAccount, p: dict):
        ch, who = p.get("channel"), p.get("participant")
        ch_id = int(getattr(ch, "id", None) or getattr(ch, "channel_id", None) or 0)
        uid = acc.user_id if who == "me" else int(getattr(who, "id", 0) or 0)
        if uid not in self.members.get(ch_id, []):
            raise telethon_error("UserNotParticipantError")
        return tl_type("ChannelParticipants")(participant=tl_type("ChannelParticipant")(
            user_id=uid, date=self.joined.get((ch_id, uid), datetime(2026, 1, 1, tzinfo=timezone.utc))))

    def _on_GetParticipantsRequest(self, acc: FakeAccount, p: dict):
        ch = p.get("channel")
        ch_id = int(getattr(ch, "id", None) or getattr(ch, "channel_id", None) or 0)
        old = datetime(2026, 1, 1, tzinfo=timezone.utc)
        uids = self.members.get(ch_id, [])[-int(p.get("limit") or 0):]
        # Как Telegram: участники и рядом сами пользователи (кого двойник знает).
        users = [self.entities[u] for u in uids
                 if isinstance(self.entities.get(u), tl_type("User"))]
        return tl_type("ChannelParticipants")(participants=[
            tl_type("ChannelParticipant")(user_id=uid, date=self.joined.get((ch_id, uid), old))
            for uid in uids], users=users, chats=[ch])

    def _on_GetStateRequest(self, acc: FakeAccount, p: dict):
        return tl_type("State")(date=self.clock())

    def _on_GetAdminLogRequest(self, acc: FakeAccount, p: dict):
        ch = p.get("channel")
        ch_id = int(getattr(ch, "id", None) or getattr(ch, "channel_id", None) or 0)
        return tl_type("AdminLogResults")(events=list(reversed(self.admin_log.get(ch_id, []))))

    def _on_JoinChannelRequest(self, acc: FakeAccount, p: dict):
        """Вступление: аккаунт становится участником, в ответе — сам чат.
        Повторное вступление идемпотентно (участником второй раз не станет),
        но сам повторный запрос остаётся в calls: его считают тесты."""
        ch = p.get("channel")
        ch_id = int(getattr(ch, "id", None) or getattr(ch, "channel_id", None) or 0)
        members = self.members.setdefault(ch_id, [])
        if acc.user_id not in members:
            members.append(acc.user_id)
        return tl_type("Updates")(updates=[], users=[], chats=[self.entities.get(ch_id, ch)])

    def _on_UpdateUsernameRequest(self, acc: FakeAccount, p: dict):
        acc.username = p.get("username") or (p.get("_args") or [None])[0]
        return acc.user()

    # ── установка ─────────────────────────────────────────────────────────
    def _getattr_for(self, modname: str, original):
        def _getattr(name: str):
            if name in ("TelegramClient",):
                return FakeTelegramClient
            if name == "StringSession":
                return FakeStringSession
            if name.endswith("Error") or name.endswith("Exception"):
                return original(name)
            if name == "functions":
                return _Namespace("functions")
            if name == "types":
                return _Namespace("types")
            if ".functions" in modname and name[:1].isupper():
                return tl_request(name)
            if ".types" in modname and name[:1].isupper():
                return tl_type(name)
            return original(name)
        return _getattr

    def _patch_module(self, mod):
        original = mod.__dict__.get("__getattr__")
        if original is None or getattr(original, "_double", False):
            return
        self._saved.append((mod, "__getattr__", original))
        g = self._getattr_for(mod.__name__, original)
        g._double = True  # type: ignore[attr-defined]
        mod.__getattr__ = g
        for name, repl in (("TelegramClient", FakeTelegramClient), ("StringSession", FakeStringSession)):
            if name in mod.__dict__:
                self._saved.append((mod, name, mod.__dict__[name]))
                setattr(mod, name, repl)

    @classmethod
    def install(cls) -> "TelegramDouble":
        assert cls._installed is None, "двойник уже установлен"
        import telethon  # noqa: F401 — заглушка conftest
        assert type(getattr(telethon.__spec__, "loader", None)).__name__ == "_TelethonFinder", \
            "двойник ставится только поверх заглушки telethon из conftest"
        d = cls()
        FakeTelegramClient.double = d
        for name in list(sys.modules):
            if name == "telethon" or name.startswith("telethon."):
                d._patch_module(sys.modules[name])

        class _Finder:
            # Подмодули telethon, впервые импортируемые во время теста, тоже
            # получают двойник: заглушка создаёт модуль, мы его дооснащаем.
            def find_spec(self, fullname, path=None, target=None):
                if not (fullname == "telethon" or fullname.startswith("telethon.")):
                    return None
                for f in sys.meta_path:
                    if f is self:
                        continue
                    spec = getattr(f, "find_spec", lambda *a: None)(fullname, path, target)
                    if spec is not None:
                        loader = spec.loader
                        create = loader.create_module

                        class _L:
                            def create_module(_s, spec_):
                                m = create(spec_)
                                d._patch_module(m)
                                return m

                            def exec_module(_s, module):
                                return loader.exec_module(module)
                        spec.loader = _L()
                        return spec
                return None
        d._finder = _Finder()
        sys.meta_path.insert(0, d._finder)
        cls._installed = d
        return d

    def uninstall(self) -> None:
        if self._finder in sys.meta_path:
            sys.meta_path.remove(self._finder)
        for mod, name, value in reversed(self._saved):
            setattr(mod, name, value)
        # Модули, созданные при двойнике, оставили его __getattr__ — вернуть заглушку.
        for name in list(sys.modules):
            m = sys.modules[name]
            if (name == "telethon" or name.startswith("telethon.")) and \
                    getattr(m.__dict__.get("__getattr__"), "_double", False):
                del sys.modules[name]
        self._saved.clear()
        type(self)._installed = None
