"""Инвайт в канал: флот получает админку и приглашает, а не пропускает ход.

Жалоба владельца (16.12.2026): «во время инвайтинга в чаты или каналы аккаунты
флота не получают админку и не начинают инвайтить, пропускают свой ход, и
операция имеет ошибки вместо исполнения».

Две первопричины, обе — в слое Telegram, поэтому стенд держит НАСТОЯЩИЕ
`invite_batch`, `add_via_promote` и `promote_to_admin_ex`, а заглушен только
сам Telegram — маленькой моделью канала с правилами, которые Telegram
действительно применяет:

1. Админ передаёт только те права, что есть у него самого. Промоутер —
   не создатель, а админ с «Назначать админов»; анонимности у него нет. Выдача
   с anonymous=True получает RIGHT_FORBIDDEN на КАЖДОМ инвайтере — раньше это
   шло «error» → три отказа → аккаунт выводился из круга «без прав».
2. InviteToChannel от аккаунта, который в канале не админ, — CHAT_WRITE_FORBIDDEN.
   Раньше это считалось «group error»: первый же инвайтер без прав объявлял
   канал закрытым, прогон вставал с ошибкой, и выдача прав «на лету» не
   запускалась вовсе.

Прогон операции — по живому Postgres (`INFRAGRAM_TEST_DSN`), как остальные
сквозные тесты инвайта. Модульные проверки ниже базы не требуют.
"""
from __future__ import annotations

import asyncio
import glob
import json
import os
import re
from types import SimpleNamespace

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")

OWNER = 995161
UID_BASE = 810000


# ── Модель канала Telegram ──────────────────────────────────────────────────

class _Rights:
    _FLAGS = ("post_messages", "edit_messages", "delete_messages", "ban_users",
              "invite_users", "pin_messages", "add_admins", "manage_call", "other",
              "change_info", "anonymous", "manage_topics")

    def __init__(self, **kw):
        for f in self._FLAGS:
            setattr(self, f, bool(kw.get(f, False)))

    def granted(self) -> set:
        return {f for f in self._FLAGS if getattr(self, f)}


class _InviteReq:
    def __init__(self, channel=None, users=None):
        self.users = list(users or [])


class _EditAdminReq:
    def __init__(self, channel=None, user_id=None, admin_rights=None, rank=""):
        self.user = user_id
        self.rights = admin_rights


class _PeerUser:
    def __init__(self, user_id):
        self.user_id = user_id


class _Channel:
    """Канал: создатель НЕ в операции; промоутер — админ с invite_users+add_admins,
    без анонимности (так выглядит аккаунт, которому владелец «дал админку»)."""

    def __init__(self, promoter_uid: int, promoter_rights: set):
        import importlib
        self.E = importlib.import_module("telethon.errors")
        self.members: set = {promoter_uid}
        self.admins: dict = {promoter_uid: set(promoter_rights)}
        self.added: list = []        # приглашённые цели (user id)
        self.edit_calls: list = []   # (кто, кому, запрошенные права, исход)

    def call(self, caller_uid: int, req):
        E = self.E
        if isinstance(req, _InviteReq):
            if "invite_users" not in self.admins.get(caller_uid, set()):
                # Не админ канала (или не участник) — так отвечает Telegram.
                raise E.ChatWriteForbiddenError("CHAT_WRITE_FORBIDDEN")
            for u in req.users:
                self.members.add(int(u.id))
                self.added.append(int(u.id))
            return SimpleNamespace(missing_invitees=[])
        if isinstance(req, _EditAdminReq):
            mine = self.admins.get(caller_uid, set())
            want = req.rights.granted()
            target = int(req.user.user_id if hasattr(req.user, "user_id") else req.user.id)
            if "add_admins" not in mine:
                self.edit_calls.append((caller_uid, target, want, "admin_required"))
                raise E.ChatAdminRequiredError("CHAT_ADMIN_REQUIRED")
            if not want <= mine:
                # Админ выдаёт только свои права.
                self.edit_calls.append((caller_uid, target, want, "right_forbidden"))
                raise E.RightForbiddenError("RIGHT_FORBIDDEN")
            if target not in self.members and not want:
                raise E.UserNotParticipantError("USER_NOT_PARTICIPANT")
            self.members.add(target)
            if want:
                self.admins[target] = set(want)
            else:
                self.admins.pop(target, None)
            self.edit_calls.append((caller_uid, target, want, "ok"))
            return SimpleNamespace()
        raise AssertionError(f"неожиданный запрос {req!r}")


class _Client:
    def __init__(self, world: _Channel, uid: int):
        self.world, self.uid = world, uid

    async def connect(self):
        return None

    async def disconnect(self):
        return None

    def is_connected(self):
        return True

    async def get_entity(self, ref):
        if isinstance(ref, int):
            return SimpleNamespace(id=ref)
        return SimpleNamespace(id=500000 + int(str(ref).lstrip("@u")))

    async def get_input_entity(self, peer):
        return SimpleNamespace(user_id=int(peer.user_id))

    async def get_participants(self, *a, **k):
        return []

    async def __call__(self, req):
        return self.world.call(self.uid, req)


@pytest.fixture
def tg(monkeypatch):
    """Подменяет Telegram моделью канала; возвращает фабрику мира."""
    import telethon.tl.functions.channels as ch
    import telethon.tl.types as tt
    from services import account_manager as am, mass_inviter_engine as inv

    monkeypatch.setattr(ch, "InviteToChannelRequest", _InviteReq, raising=False)
    monkeypatch.setattr(ch, "EditAdminRequest", _EditAdminReq, raising=False)
    monkeypatch.setattr(tt, "ChatAdminRights", _Rights, raising=False)
    monkeypatch.setattr(tt, "PeerUser", _PeerUser, raising=False)

    holder: dict = {}

    def _uid(session) -> int:
        return UID_BASE + int(str(session).lstrip("s"))

    async def _connect(session, acc=None, *a, **k):
        return _Client(holder["world"], _uid(session))

    def _make(session, acc=None, *a, **k):
        return _Client(holder["world"], _uid(session))

    async def _resolve_group(client, ref, acc_id=None):
        return SimpleNamespace(id=1, username="target")

    async def _resolve_chan(client, ref, access_hash=0):
        return SimpleNamespace(id=1)

    async def _noop(*a, **k):
        return None

    monkeypatch.setattr(am, "connect_client", _connect)
    monkeypatch.setattr(am, "_make_client", _make)
    monkeypatch.setattr(am, "_resolve_channel_peer", _resolve_chan)
    monkeypatch.setattr(am, "safe_disconnect", _noop)
    monkeypatch.setattr(inv, "_resolve_group_entity", _resolve_group)
    monkeypatch.setattr(inv, "_safe_disconnect", _noop)

    _real_sleep = asyncio.sleep

    async def _fast(*a, **k):
        await _real_sleep(0)
    monkeypatch.setattr(asyncio, "sleep", _fast)

    def _world(promoter_uid: int, rights: set) -> _Channel:
        holder["world"] = _Channel(promoter_uid, rights)
        return holder["world"]
    return _world


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


PROMOTER_RIGHTS = {"invite_users", "add_admins", "post_messages"}


# ── Модульно: каждая первопричина по отдельности ─────────────────────────────

def test_non_admin_invite_is_account_problem_not_closed_chat(tg):
    """CHAT_WRITE_FORBIDDEN на инвайте — права ЭТОГО аккаунта, не закрытый чат."""
    from services import mass_inviter_engine as inv
    world = tg(UID_BASE + 0, PROMOTER_RIGHTS)
    for bulk in (False, True):
        res = _run(inv.invite_batch("s1", {"id": 1}, "@target", ["@u1", "@u2"],
                                    bulk=bulk))
        assert res["no_rights"] is True, (bulk, res)
        assert not any(str(e).startswith("group error") for e in res["errors"]), (
            bulk, res["errors"])
        # цели не тронуты Telegram — обе возвращаются в очередь
        assert set(res["untried"]) == {"@u1", "@u2"}, (bulk, res)
    assert world.added == []


def test_promoter_without_anonymity_still_grants_rights(tg):
    """Промоутер-не-создатель без анонимности: права выдаются (без неё)."""
    from services import account_manager as am
    world = tg(UID_BASE + 0, PROMOTER_RIGHTS)
    world.members.add(UID_BASE + 1)
    ok, why = _run(am.promote_to_admin_ex(
        "s0", "@target", UID_BASE + 1, _acc={"id": 0}, invite_users=True,
        post_messages=False, anonymous=True))
    assert (ok, why) == (True, ""), world.edit_calls
    assert "invite_users" in world.admins[UID_BASE + 1]
    assert "anonymous" not in world.admins[UID_BASE + 1]


def test_anonymity_kept_when_promoter_has_it(tg):
    """Пожелание владельца «все админы анонимны» не теряется там, где возможно."""
    from services import account_manager as am
    world = tg(UID_BASE + 0, PROMOTER_RIGHTS | {"anonymous"})
    world.members.add(UID_BASE + 1)
    ok, _ = _run(am.promote_to_admin_ex(
        "s0", "@target", UID_BASE + 1, _acc={"id": 0}, invite_users=True,
        post_messages=False, anonymous=True))
    assert ok
    assert "anonymous" in world.admins[UID_BASE + 1]


def test_promoter_lacking_granted_right_is_final_refusal(tg):
    """Нет самого выдаваемого права — окончательный отказ с понятной причиной,
    а не «error», который повторяют до вывода аккаунта из круга."""
    from services import account_manager as am
    world = tg(UID_BASE + 0, {"add_admins"})
    world.members.add(UID_BASE + 1)
    ok, why = _run(am.promote_to_admin_ex(
        "s0", "@target", UID_BASE + 1, _acc={"id": 0}, invite_users=True,
        post_messages=False, anonymous=True))
    assert (ok, why) == (False, "rights_forbidden")


def test_promote_trick_without_anonymity_adds_targets(tg):
    """Промоут-трюк от инвайтера без анонимности не списывает весь батч."""
    from services import mass_inviter_engine as inv
    world = tg(UID_BASE + 0, PROMOTER_RIGHTS)
    world.admins[UID_BASE + 1] = {"invite_users", "add_admins"}
    res = _run(inv.add_via_promote("s1", {"id": 1}, "@target", ["@u3", "@u4"]))
    assert res["ok"] == 2, res
    assert {500003, 500004} <= world.members


# ── Сквозной прогон операции по живому Postgres ──────────────────────────────

@pytest.fixture
def pg():
    if not DSN:
        pytest.skip("нужен живой Postgres (INFRAGRAM_TEST_DSN)")
    import asyncpg
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    async def _boot():
        conn = await asyncpg.connect(DSN)
        for f in ["schema.sql"] + sorted(
                glob.glob("schema_v*.sql"),
                key=lambda p: int(re.search(r"schema_v(\d+)", p).group(1))):
            try:
                await conn.execute(open(f, encoding="utf-8").read())
            except Exception:
                pass
        await conn.close()
        return await asyncpg.create_pool(DSN, min_size=1, max_size=4)

    try:
        pool = loop.run_until_complete(_boot())
    except Exception as exc:
        loop.close()
        pytest.skip(f"Postgres недоступен: {str(exc)[:120]}")
    yield pool, loop
    loop.run_until_complete(pool.close())
    loop.close()


def _seed(pool, loop, n_acc: int, n_users: int):
    async def _s():
        for t in ("tg_accounts", "parsed_audiences", "parser_runs",
                  "operation_queue", "invite_target_log"):
            try:
                await pool.execute(f"DELETE FROM {t} WHERE owner_id=$1", OWNER)
            except Exception:
                pass
        ids = []
        for i in range(n_acc):
            ids.append(await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,acc_status,"
                "first_name,tg_user_id) VALUES($1,$2,$3,TRUE,'active',$4,$5) RETURNING id",
                OWNER, f"+7996{OWNER % 100}{i:05d}", f"s{i}", f"A{i}", UID_BASE + i))
        run_id = await pool.fetchval(
            "INSERT INTO parser_runs(owner_id,source_type,source_ref,parse_type,status) "
            "VALUES($1,'channel','X','members','done') RETURNING id", OWNER)
        for u in range(n_users):
            await pool.execute(
                "INSERT INTO parsed_audiences(owner_id,source_type,source_id,parse_run_id,"
                "tg_user_id,username) VALUES($1,'channel',$2,$2,$3,$4)",
                OWNER, run_id, 500000 + u, f"u{u}")
        return ids, run_id
    return loop.run_until_complete(_s())


def _launch(pool, loop, ids, run_id, n_users, **extra):
    from services import op_worker as w

    async def _go():
        params = {"group": "@target", "source": "parsed", "parse_run_id": run_id,
                  "account_ids": ids, "auto_promote": True, "promote_trick": True,
                  "one_pass": True, "per_account_limit": 5}
        params.update(extra)
        op_id = await pool.fetchval(
            "INSERT INTO operation_queue(owner_id,op_type,status,params,total_items,label) "
            "VALUES($1,'mass_invite','pending',$2,$3,'e2e') RETURNING id",
            OWNER, json.dumps(params), n_users)
        rows = await pool.fetch(
            "UPDATE operation_queue SET status='running',started_at=now() WHERE id=$1 "
            "RETURNING id,owner_id,op_type,params", op_id)
        await w._run_op_task(pool, None, dict(rows[0]))
        return await pool.fetchrow(
            "SELECT status, done_items, result->>'summary' AS summary FROM operation_queue "
            "WHERE id=$1", op_id)
    return loop.run_until_complete(_go())


@pytest.fixture
def fleet_stubs(monkeypatch, tg):
    """Всё, что не Telegram-права: права промоутера отдаём из модели канала,
    вступление кладёт аккаунт в участники, поведенческие паузы — пустые."""
    from services import account_manager as am, invite_behavior
    from services import mass_inviter_engine as inv
    holder: dict = {}

    async def _admin_status(session, acc, group):
        world = holder["world"]
        uid = UID_BASE + int(str(session).lstrip("s"))
        return {"ok": True, "channel_id": 1,
                "can_promote": "add_admins" in world.admins.get(uid, set()),
                "can_invite": "invite_users" in world.admins.get(uid, set())}

    async def _join(session, ref, _acc=None, **k):
        holder["world"].members.add(UID_BASE + int(str(session).lstrip("s")))
        return {"title": "T", "channel_id": 1}

    async def _self_uid(session, _acc=None):
        return UID_BASE + int(str(session).lstrip("s"))

    async def _noop(*a, **k):
        return None

    monkeypatch.setattr(inv, "channel_admin_status", _admin_status)
    monkeypatch.setattr(am, "join_channel", _join)
    monkeypatch.setattr(am, "resolve_self_user_id", _self_uid)
    monkeypatch.setattr(am, "view_recent_posts", _noop)
    monkeypatch.setattr(invite_behavior, "humanize", _noop)

    def _world(promoter_uid, rights):
        holder["world"] = tg(promoter_uid, rights)
        return holder["world"]
    return _world


def test_whole_fleet_gets_admin_and_invites_in_channel(pg, fleet_stubs):
    """Канал, промоутер — админ без анонимности, ещё 5 аккаунтов без прав.

    Ожидание: каждый инвайтер получил право приглашать и пригласил свою долю;
    операция исполнена целиком, а не встала с «группа недоступна»."""
    pool, loop = pg
    ids, run_id = _seed(pool, loop, n_acc=6, n_users=30)
    world = fleet_stubs(UID_BASE + 0, PROMOTER_RIGHTS)

    row = _launch(pool, loop, ids, run_id, 30)

    fleet = {UID_BASE + i for i in range(1, 6)}
    granted = {u for u in fleet if "invite_users" in world.admins.get(u, set())}
    # права могли уже снять по ротации мест — смотрим на факт успешной выдачи
    granted |= {t for (_c, t, want, res) in world.edit_calls
                if res == "ok" and "invite_users" in want}
    assert granted == fleet, (sorted(granted), world.edit_calls[:8], row["summary"])
    assert len(set(world.added)) == 30, (len(set(world.added)), row["summary"])
    assert row["done_items"] == 30, row["summary"]
    assert row["status"] == "done", row["summary"]
    assert "недоступн" not in (row["summary"] or "").lower(), row["summary"]


def test_promote_call_timeout_covers_the_cache_warmup():
    """Внешний потолок выдачи прав не короче её собственных шагов.

    Промоутер на свежем подключении не видит инвайтера по голому id и греет кэш
    участниками канала (до 60с) — после подключения (до 30с) и перед EditAdmin
    (до 45с). Внешние 45с обрывали выдачу посреди прогрева в любом крупном
    канале: TimeoutError шёл как «error», после трёх таких инвайтер выводился
    из круга «без прав», хотя права ему выдавались штатно."""
    import inspect
    from services import account_manager as am, op_worker as w
    assert w._PROMOTE_CALL_TIMEOUT_S >= am._CONNECT_TIMEOUT + 60 + am._OP_TIMEOUT
    src = inspect.getsource(w._exec_mass_invite)
    n_calls = src.count("promote_to_admin_ex(")
    assert n_calls >= 2
    assert src.count("timeout=_PROMOTE_CALL_TIMEOUT_S") == n_calls, (
        "каждая выдача прав в инвайте обязана ждать полный потолок")
