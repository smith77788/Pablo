"""Прямые приглашения целиком: ручки мини-аппа → очередь → исполнитель → двойник
Telegram → журнал в настоящем Postgres. Синтетика, сети нет."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import asyncpg
import pytest
from aiohttp.test_utils import TestClient, TestServer

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401 (pytest fixture)
from tests.test_e2e_on_telegram_double_postgres import (  # noqa: F401 (pytest fixtures)
    _api, _auth, _calls, _import, _no_pacing, _run_queue, _run_until, double, owner)

BASE = "/api/miniapp/direct_invites"
INVITE = "InviteToChannelRequest"


class Stand:
    def __init__(self, http, pool, owner, acc, acc_id, chat, tg, monkeypatch):
        self.http, self.pool, self.owner, self.acc, self.acc_id = http, pool, owner, acc, acc_id
        self.chat, self.tg = chat, tg
        self.shift = 0
        from services.direct_invite import operation
        now = lambda: datetime.now(timezone.utc) + timedelta(seconds=self.shift)  # noqa: E731
        tg.clock = now
        monkeypatch.setattr(operation, "_clock", lambda: int(now().timestamp()))

    async def call(self, method, path, body=None, *, status=200, uid=None):
        r = await self.http.request(method, BASE + path, headers=_auth(uid or self.owner), json=body)
        data = await r.json()
        assert r.status == status, (r.status, data)
        return data

    async def compile(self, *people, save=True, **extra):
        return (await self.call("POST", "/compile", {
            "channel_id": self.chat.id, "save": save,
            "people": [{"person": p, "consent_note": "Попросил в переписке", **extra} for p in people]}))["items"]

    async def run(self, *ids, mode="send"):
        op = (await self.call("POST", "/run", {"ids": list(ids), "mode": mode}))["op_id"]
        await _run_queue(self.pool)
        return op

    async def get(self, cid):
        return (await self.call("GET", f"/{cid}"))["invite"]

    def invites(self):
        return len(_calls(self.acc, INVITE))


@pytest.fixture
async def stand(migrated_local_dsn, monkeypatch, double, owner):  # noqa: F811
    acc = double.account("+79990007001", first_name="Анна")
    chat = double.channel("direct_chat", title="Клуб", megagroup=True)
    pool, app = await _api(migrated_local_dsn, monkeypatch)
    async with TestClient(TestServer(app)) as http:
        acc_id = (await _import(http, pool, owner, [acc]))[0]
        await pool.execute(
            "INSERT INTO managed_channels(owner_id, acc_id, channel_id, title, username, is_admin) "
            "VALUES($1,$2,$3,'Клуб','direct_chat',true)", owner, acc_id, chat.id)
        yield Stand(http, pool, owner, acc, acc_id, chat, double, monkeypatch)
    await pool.close()


@pytest.mark.asyncio
async def test_an_invitation_is_confirmed_by_evidence_and_closes_other_doors(stand):
    stand.tg.person("ivan")
    [item] = await stand.compile("@Ivan")
    assert item["ready"] and item["id"], item
    op = await stand.run(item["id"])
    got = await stand.get(item["id"])
    assert (got["status"], got["chain_ok"], stand.invites()) == ("confirmed", True, 1), got
    assert [h["kind"] for h in got["history"]] == ["compiled", "queued", "probe", "dispatch", "answer", "probe"]
    row = await stand.pool.fetchrow("SELECT status, result FROM operation_queue WHERE id=$1", op)
    assert row["status"] == "done", dict(row)
    log = await stand.pool.fetchrow("SELECT target, status, outcome FROM operation_log WHERE op_id=$1", op)
    assert tuple(log) == ("@ivan", "ok", "ok")
    # Массовый инвайт и бот этого человека сюда больше не позовут.
    from services import invite_dedup
    left, dup, _ = await invite_dedup.filter_new(
        stand.pool, stand.owner, invite_dedup.dedup_keys("@direct_chat"), ["@ivan"])
    assert (left, dup) == ([], 1)


@pytest.mark.asyncio
async def test_a_lost_answer_is_resolved_by_reading_and_never_sent_twice(stand):
    stand.tg.person("lost")
    stand.acc.lose_answer(INVITE)
    [item] = await stand.compile("@lost")
    await stand.run(item["id"])
    got = await stand.get(item["id"])
    assert (got["status"], stand.invites()) == ("confirmed", 1), got
    assert "Журнал чата подтверждает" in got["why"]


@pytest.mark.asyncio
async def test_added_and_left_after_a_lost_answer_is_not_pulled_back(stand):
    """Ответ потерян, человек добавлен и вышел. Повтор втащил бы его второй раз."""
    who = stand.tg.person("gone_away")
    stand.acc.lose_answer(INVITE)
    real = stand.tg._on_InviteToChannelRequest

    def add_then_leave(acc, p):
        res = real(acc, p)
        stand.tg.leave(stand.chat, who)
        return res
    stand.tg._on_InviteToChannelRequest = add_then_leave
    [item] = await stand.compile("@gone_away")
    await stand.run(item["id"])
    got = await stand.get(item["id"])
    assert (got["status"], stand.invites()) == ("left", 1), got
    assert "send" not in got["actions"]
    await stand.call("POST", "/run", {"ids": [item["id"]]}, status=409)
    # Новый контракт на того же человека без его просьбы тоже не соберётся.
    [again] = await stand.compile("@gone_away")
    assert [p["code"] for p in again["problems"]] == ["prior_invite"], again


@pytest.mark.asyncio
async def test_a_request_that_never_arrived_stays_unknown_until_the_log_speaks(stand):
    stand.tg.person("quiet")
    stand.tg.person("other")
    stand.acc.fail(INVITE, "TimeoutError", times=1)
    [item] = await stand.compile("@quiet")
    await stand.run(item["id"])
    got = await stand.get(item["id"])
    assert got["status"] == "unknown" and "send" not in got["actions"], got
    # Другое приглашение доказывает, что журнал чата их пишет.
    [other] = await stand.compile("@other")
    await stand.run(other["id"])
    stand.shift = 300
    await stand.run(item["id"], mode="check")
    got = await stand.get(item["id"])
    assert got["status"] == "not_applied" and "send" in got["actions"], got
    await stand.run(item["id"])
    assert (await stand.get(item["id"]))["status"] == "confirmed"


@pytest.mark.asyncio
async def test_privacy_refusal_names_the_component(stand):
    stand.tg.person("shy", privacy=True)
    [item] = await stand.compile("@shy")
    await stand.run(item["id"])
    got = await stand.get(item["id"])
    assert (got["status"], got["component"]) == ("refused", "person"), got
    assert await stand.pool.fetchval("SELECT count(*) FROM invite_target_log WHERE owner_id=$1", stand.owner) == 0


@pytest.mark.asyncio
async def test_a_restricted_account_stops_and_is_not_replaced(stand):
    for n in ("a_one", "a_two"):
        stand.tg.person(n)
    spare = stand.tg.account("+79990007002", first_name="Запасной")
    await _import(stand.http, stand.pool, stand.owner, [spare])
    stand.acc.fail(INVITE, "PeerFloodError")
    ids = [x["id"] for x in await stand.compile("@a_one", "@a_two")]
    await stand.run(*ids)
    first, second = [await stand.get(i) for i in ids]
    assert (first["status"], first["component"], second["status"]) == ("not_applied", "account", "planned")
    assert _calls(spare, INVITE) == []


@pytest.mark.asyncio
async def test_opt_out_after_compiling_is_caught_at_the_door(stand):
    stand.tg.person("changed_mind")
    [item] = await stand.compile("@changed_mind")
    await stand.pool.execute("INSERT INTO contact_opt_out(owner_id, target) VALUES($1,'@changed_mind')", stand.owner)
    await stand.run(item["id"])
    got = await stand.get(item["id"])
    assert (got["status"], stand.invites()) == ("blocked", 0), got


@pytest.mark.asyncio
async def test_withdrawing_during_the_checks_prevents_sending(stand):
    stand.tg.person("late")
    [item] = await stand.compile("@late")
    hold = stand.acc.hold("GetStateRequest")       # последний шаг перед отправкой
    await stand.call("POST", "/run", {"ids": [item["id"]]})
    await _run_until(stand.pool, hold)
    got = (await stand.call("POST", f"/{item['id']}/withdraw", {}))["invite"]
    assert got["status"] == "withdrawn"
    hold.release()
    await _run_queue(stand.pool)
    assert ((await stand.get(item["id"]))["status"], stand.invites()) == ("withdrawn", 0)


@pytest.mark.asyncio
async def test_withdrawing_after_sending_keeps_the_answer(stand):
    stand.tg.person("sent")
    [item] = await stand.compile("@sent")
    hold = stand.acc.hold(INVITE)
    await stand.call("POST", "/run", {"ids": [item["id"]]})
    await _run_until(stand.pool, hold)
    await stand.call("POST", f"/{item['id']}/withdraw", {})
    hold.release()
    await _run_queue(stand.pool)
    got = await stand.get(item["id"])
    assert (got["status"], got["chain_ok"]) == ("confirmed", True), got


@pytest.mark.asyncio
async def test_two_presses_make_one_contract_and_one_dispatch(stand):
    from services.direct_invite import store
    from services.direct_invite.ledger import LedgerRaced
    stand.tg.person("twice")
    a, b = await asyncio.gather(stand.compile("@twice"), stand.compile("@twice"))
    made = [x[0]["id"] for x in (a, b) if x[0]["id"]]
    assert len(made) == 1
    one, two = [await store.one(stand.pool, stand.owner, made[0]) for _ in range(2)]
    res = await asyncio.gather(*(x.append("dispatch", 1, {"server_at": 1, "n": i})
                                 for i, x in enumerate((one, two))), return_exceptions=True)
    assert sum(isinstance(r, LedgerRaced) for r in res) == 1, res


@pytest.mark.asyncio
async def test_a_lost_database_ack_does_not_double_the_record(stand, monkeypatch):
    from services.direct_invite import store
    [item] = await stand.compile("@ack")
    ledger = await store.one(stand.pool, stand.owner, item["id"])
    real, lost = store._insert, []

    class Pool:
        """Транзакция закрылась, а подтверждение не дошло."""
        def __getattr__(self, name):
            return getattr(stand.pool, name)

        def acquire(self):
            outer = stand.pool.acquire()

            class Ctx:
                async def __aenter__(self):
                    return await outer.__aenter__()

                async def __aexit__(self, *exc):
                    await outer.__aexit__(*exc)
                    if not lost and exc[0] is None:
                        lost.append(1)
                        raise ConnectionError("ответ базы потерян")
            return Ctx()
    ledger.pool = Pool()
    await ledger.append("fault", 1, {"error": "network"})
    assert lost and real is store._insert
    assert [e.seq for e in (await store.one(stand.pool, stand.owner, item["id"])).events] == [1, 2]


@pytest.mark.asyncio
async def test_history_cannot_be_rewritten_and_belongs_to_its_owner(stand):
    [item] = await stand.compile("@mine")
    for sql in ("UPDATE direct_invite_events SET body='{}' WHERE contract_id=$1",
                "DELETE FROM direct_invite_events WHERE contract_id=$1"):
        with pytest.raises(asyncpg.RaiseError):
            await stand.pool.execute(sql, item["id"])
    stranger = stand.owner + 1
    await stand.call("GET", f"/{item['id']}", status=404, uid=stranger)
    await stand.call("POST", f"/{item['id']}/withdraw", {}, status=404, uid=stranger)
    await stand.call("POST", "/run", {"ids": [item["id"]]}, status=404, uid=stranger)
    assert (await stand.call("GET", "", uid=stranger))["items"] == []
    # Подмена в обход триггера видна по цепочке.
    async with stand.pool.acquire() as conn, conn.transaction():
        await conn.execute("SET LOCAL session_replication_role = replica")
        await conn.execute("UPDATE direct_invite_events SET at=at+1 WHERE contract_id=$1", item["id"])
    assert (await stand.get(item["id"]))["chain_ok"] is False
    await stand.pool.execute("DELETE FROM direct_invite_contracts WHERE id=$1", item["id"])
    assert await stand.pool.fetchval("SELECT count(*) FROM direct_invite_events") == 0


@pytest.mark.asyncio
async def test_the_owner_can_repeat_only_with_a_reason(stand):
    stand.tg.person("unclear")
    stand.acc.fail(INVITE, "TimeoutError", times=1)
    [item] = await stand.compile("@unclear")
    await stand.run(item["id"])
    await stand.call("POST", f"/{item['id']}/repeat", {"note": " "}, status=400)
    got = (await stand.call("POST", f"/{item['id']}/repeat", {"note": "Он подтвердил, что не получал"}))["invite"]
    assert "send" in got["actions"], got
    await stand.run(item["id"])
    assert (await stand.get(item["id"]))["status"] == "confirmed"


@pytest.mark.asyncio
async def test_a_quarantined_account_neither_sends_nor_checks(stand):
    """Карантин наступил после сборки: ни отправки, ни чтения, причина названа верно."""
    stand.tg.person("later")
    stand.tg.person("sent_before")
    [sent] = await stand.compile("@sent_before")
    stand.acc.fail(INVITE, "TimeoutError", times=1)
    await stand.run(sent["id"])
    [item] = await stand.compile("@later")
    before = stand.invites()
    await stand.pool.execute(
        "INSERT INTO restriction_events(owner_id, account_id, event_type, severity) "
        "VALUES($1,$2,'account_banned','critical')", stand.owner, stand.acc_id)
    await stand.run(item["id"])
    got = await stand.get(item["id"])
    assert (got["status"], got["component"]) == ("blocked", "infragram"), got
    assert "под ограничением" in got["why"]
    await stand.run(sent["id"], mode="check")
    checked = await stand.get(sent["id"])
    assert checked["status"] == "unknown" and "под ограничением" in checked["missing"], checked
    assert stand.invites() == before


@pytest.mark.asyncio
async def test_people_come_from_the_consent_base_without_typing(stand):
    old, fresh = datetime(2026, 1, 1, tzinfo=timezone.utc), datetime(2026, 12, 20, tzinfo=timezone.utc)
    people = {"@fresh": fresh, "@older": old, "@invited": fresh, "@refused": fresh, "+79990001122": fresh,
              "@withdrawn": fresh, "@planned": fresh}
    for i, (target, at) in enumerate(people.items()):
        stand.tg.person(target)
        await stand.pool.execute(
            "INSERT INTO consent_contacts(owner_id, target, source, consented_at, batch_id) VALUES($1,$2,$3,$4,'b')",
            stand.owner, target, "Анкета" if i else "Форма на сайте", at)
    await stand.pool.execute(
        "INSERT INTO consent_contacts(owner_id, target, source, batch_id) VALUES($1,'@stranger','Чужая','b')",
        stand.owner + 1)
    await stand.pool.execute("INSERT INTO contact_opt_out(owner_id, target) VALUES($1,'@refused')", stand.owner)
    [invited], [gone], _ = [await stand.compile(p) for p in ("@invited", "@withdrawn", "@planned")]
    await stand.run(invited["id"])
    await stand.call("POST", f"/{gone['id']}/withdraw", {})

    path = f"/waiting?channel_id={stand.chat.id}"
    got = await stand.call("GET", path)
    assert [(x["person"], x["source"], x["old"]) for x in got["items"]] == [
        ("@fresh", "Форма на сайте", False), ("@withdrawn", "Анкета", False), ("@older", "Анкета", True)]
    assert got["counts"] == {"waiting": 3, "invited": 2, "refused": 1, "phone": 1}, "сумма корзин равна базе"
    assert [x["person"] for x in (await stand.call("GET", path + "&q=САЙТ"))["items"]] == ["@fresh"]
    # Страницы: ни пропусков, ни повторов, в том числе у согласий с одной датой.
    from services.direct_invite import store
    seen, after = [], None
    for _ in range(3):
        page = await store.waiting(stand.pool, stand.owner, stand.chat.id, "", after, 1)
        seen += [x["person"] for x in page["items"]]
        if page["next"]:
            at, _, person = page["next"].partition(":")
            after = (int(at), person)
    assert (seen, page["next"]) == (["@fresh", "@withdrawn", "@older"], None)
    # Выбранного можно пригласить без пояснения: основание взято из базы.
    [item] = await stand.compile("@fresh", consent_note="")
    assert item["ready"] and item["consent"]["from"] == "base", item
    await stand.call("GET", "/waiting?channel_id=1", status=404)
    await stand.call("GET", "/waiting", status=400)
    await stand.call("GET", path, uid=stand.owner + 1, status=404)
