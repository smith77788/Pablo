"""Проект Гео-сети через подписанный HTTP, настоящий PostgreSQL и настоящий исполнитель.

Telegram подменён целиком: ни одного внешнего вызова тест не делает.
"""
from __future__ import annotations

import asyncio
import json
import os
from unittest.mock import AsyncMock

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from services.geo_os import store
from services.mini_app_auth import make_token
from tests.geo_os_data import raw_design

DSN = os.getenv("INFRAGRAM_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="нужен PostgreSQL")

ROOT = "/api/miniapp/geo_os"
MOSCOW, CHAT, TVER = "res:ru:moscow/news", "res:ru:moscow/chat", "res:ru:tver/news"


class Stand:
    """Один владелец с двумя аккаунтами, соседний владелец и подменённый Telegram."""

    def __init__(self, pool, client, owner: int, secret: str):
        self.pool, self.client, self.owner, self.other = pool, client, owner, owner + 1
        self.secret, self.calls, self.outcome = secret, [], {}

    async def http(self, method: str, path: str, body=None, *, uid=None):
        headers = {"Authorization": "Bearer " + make_token(uid or self.owner, self.secret)}
        async with self.client.request(method, ROOT + path, headers=headers, json=body) as response:
            return response.status, await response.json()

    async def ok(self, method: str, path: str, body=None):
        status, data = await self.http(method, path, body)
        assert status == 200, data
        return data

    async def account(self, name: str, owner=None) -> int:
        return await self.pool.fetchval(
            "INSERT INTO tg_accounts(owner_id,phone,session_str,first_name) VALUES($1,$2,'synthetic',$3) RETURNING id",
            owner or self.owner, f"fixture:{self.owner}:{name}", name)

    def design(self, **extra) -> dict:
        raw = raw_design(roles=[{"key": "main", "title": "Создатели", "accounts": self.accounts}], **extra)
        # Адреса уникальны для каждого теста: каталог общий на всю базу.
        for component in raw["components"]:
            component["settings"]["username"] = component["settings"]["username"].replace("geo_", f"g{self.owner}_")
        return raw

    async def project(self, key="request-1", **extra) -> int:
        return (await self.ok("POST", "/projects", {
            "name": "Сеть", "design": self.design(**extra), "request_key": f"{key}-{self.owner}"}))["id"]

    async def approve(self, pid: int, addresses=None) -> dict:
        plan = (await self.ok("POST", f"/{pid}/view", {}))["plan"]
        chosen = addresses or [c["address"] for c in plan["changes"] if c["readiness"] == "ready"]
        return (await self.ok("POST", f"/{pid}/approve", {"digest": plan["digest"], "addresses": chosen}))["approval"]

    async def states(self, pid: int) -> dict:
        nodes = (await self.ok("POST", f"/{pid}/view", {}))["twin"]["nodes"]
        return {n["address"]: (n["evidence"]["state"], n["evidence"]["stage"]) for n in nodes if n["level"] == "resource"}

    async def work(self, op_id: str, *, crash=False) -> None:
        """Выполнить операцию штатным исполнителем, как это делает воркер."""
        from services import op_worker

        row = await self.pool.fetchrow(
            "UPDATE operation_queue SET status='running' WHERE id=$1 RETURNING params", int(op_id))
        run = op_worker._exec_global_presence_channel(self.pool, None, int(op_id), self.owner, json.loads(row["params"]))
        if crash:
            with pytest.raises(asyncio.CancelledError):
                await run
        else:
            await run
        await self.pool.execute("UPDATE operation_queue SET status=$2, finished_at=now() WHERE id=$1",
                                int(op_id), "failed" if crash else "done")


class Card:
    """Карточка канала в подменённом Telegram: что стоит и как отвечает."""

    def __init__(self, monkeypatch, **cards):
        from services import channel_settings

        self.cards, self.sent, self.fail, self.blind = cards, [], {}, set()
        monkeypatch.setattr(channel_settings, "_open", self._open)
        monkeypatch.setattr(channel_settings, "_read", self._read)
        monkeypatch.setattr(channel_settings, "_card_request", lambda _peer, field, value: (field, value))
        monkeypatch.setattr("services.account_manager.safe_disconnect", AsyncMock())

    async def _open(self, _session, _acc, channel_id, _hash, _username):
        async def client(request):
            field, value = request
            self.sent.append((channel_id, field))
            if (channel_id, field) in self.fail:
                raise self.fail[channel_id, field]
            self.cards[channel_id][field] = value
        return client, None

    async def _read(self, _client, _peer, channel_id):
        if channel_id in self.blind and self.sent:
            raise TimeoutError
        return dict(self.cards[channel_id])


async def sync(s, op_id: str, *, status="done") -> dict:
    from services.geo_os import sync as executor

    params = json.loads(await s.pool.fetchval("UPDATE operation_queue SET status='running' WHERE id=$1 RETURNING params", int(op_id)))
    result = await executor.execute(s.pool, int(op_id), s.owner, params)
    await s.pool.execute("UPDATE operation_queue SET status=$2, finished_at=now() WHERE id=$1", int(op_id), status)
    return result


def drive(monkeypatch, owner: int, scenario) -> None:
    from services import account_manager, mini_app_api, op_worker, operation_bus, resource_selector, session_simulator

    secret = "123456:synthetic-geo-os"
    monkeypatch.setenv("BOT_TOKEN", secret)
    monkeypatch.setattr(operation_bus, "_enforce_min_plan", AsyncMock(return_value=False))
    monkeypatch.setattr(operation_bus, "_enforce_immunity", AsyncMock())
    monkeypatch.setattr(op_worker, "_is_cancelled", AsyncMock(return_value=False))
    monkeypatch.setattr(op_worker._infra_mem, "is_account_quarantined", AsyncMock(return_value=False))
    monkeypatch.setattr(op_worker, "release_accounts", AsyncMock())
    monkeypatch.setattr(op_worker, "cancellable_pause", AsyncMock())
    monkeypatch.setattr(session_simulator, "typing_delay", AsyncMock())
    monkeypatch.setattr(session_simulator, "chaos_factor", lambda *args: 0.0)

    async def main():
        async with asyncpg.create_pool(DSN, min_size=4, max_size=10) as pool:
            # База может быть долгоживущей: след прошлого прогона не должен влиять на этот.
            async def wipe():
                for table in ("geo_projects", "operation_queue", "global_presence_plans", "managed_channels",
                              "tg_accounts"):
                    await pool.execute(f"DELETE FROM {table} WHERE owner_id=ANY($1::bigint[])", [owner, owner + 1])

            await wipe()
            try:
                app = web.Application()
                mini_app_api.setup_routes(app, pool)
                async with TestClient(TestServer(app)) as client:
                    s = Stand(pool, client, owner, secret)
                    s.accounts = [await s.account("Первый"), await s.account("Второй")]

                    async def create(_session, title, **_kw):
                        s.calls.append(title)
                        outcome = s.outcome.get(title)
                        if isinstance(outcome, BaseException):
                            raise outcome
                        return outcome or {"channel_id": owner * 1000 + len(s.calls), "access_hash": 1, "title": title}

                    async def active(_pool, _owner, *_a, **_kw):
                        return [dict(r) for r in await pool.fetch(
                            "SELECT id, phone, session_str, 0.9 AS trust_score FROM tg_accounts WHERE owner_id=$1 ORDER BY id",
                            owner)]

                    async def claim(ids, *_a, **_kw):
                        return list(ids)

                    monkeypatch.setattr(account_manager, "create_channel", create)
                    monkeypatch.setattr(account_manager, "set_channel_username", AsyncMock(return_value=None))
                    monkeypatch.setattr(account_manager, "set_channel_photo", AsyncMock(return_value=None))
                    monkeypatch.setattr(account_manager, "post_to_channel", AsyncMock(return_value={"msg_id": 1}))
                    monkeypatch.setattr(resource_selector, "select_all_active", active)
                    monkeypatch.setattr(op_worker, "try_claim_accounts", claim)
                    await scenario(s)
            finally:
                # Сценарий правки после запуска оставляет операцию «pending»: без чистки
                # её забирает воркер соседнего теста той же части прогона.
                await wipe()

    asyncio.run(main())


def test_from_design_to_a_proven_network(monkeypatch):
    async def scenario(s):
        pid = await s.project()
        first = await s.ok("POST", f"/{pid}/view", {})
        assert first["plan"]["counts"] == {"ready": 3, "waits": 3, "blocked": 0, "manual": 0}
        assert set((await s.states(pid)).values()) == {("planned", "intent")}

        approval = await s.approve(pid)
        # Подтверждение само ничего не запускает.
        assert await s.pool.fetchval("SELECT count(*) FROM global_presence_plans WHERE owner_id=$1", s.owner) == 0
        launched = await s.ok("POST", f"/{pid}/launch", {"approval_id": approval["id"]})
        again = await s.ok("POST", f"/{pid}/launch", {"approval_id": approval["id"]})
        assert launched == again and len(launched["operations"]) == 1       # повтор нажатия — та же операция
        # Второй рубеж: даже мимо launch() одно подтверждение не создаёт планы дважды.
        async with s.pool.acquire() as conn, conn.transaction():
            assert await store._materialize(conn, s.owner, {"id": pid, "name": "x"}, approval, []) == [
                o["plan_id"] for o in launched["operations"]]
        assert set((await s.states(pid)).values()) == {("planned", "queued"), ("planned", "intent")}

        await s.work(launched["operations"][0]["op_id"])
        assert sorted(s.calls) == ["Новости Берлин", "Новости Москва", "Новости Тверь"]
        data = await s.ok("POST", f"/{pid}/view", {})
        assert data["twin"]["counts"] == {"planned": 3, "exists": 0, "confirmed": 3, "missing": 0, "unknown": 0}
        assert data["plan"]["counts"]["ready"] == 3                         # чаты дождались каналов
        used = await s.pool.fetch(
            "SELECT t.selected_account_id AS want, c.acc_id AS have FROM global_presence_targets t "
            "JOIN managed_channels c ON c.channel_id=t.result_asset_id AND c.owner_id=$1", s.owner)
        assert len(used) == 3 and all(r["want"] == r["have"] for r in used)

        proof = await s.ok("GET", f"/{pid}/approvals/{approval['id']}")
        assert proof["same"] and len(proof["changes"]) == 3                  # план пересобран из снимка
        assert (await s.ok("POST", f"/{pid}/observe", {}))["changed"] == 3
        assert (await s.ok("POST", f"/{pid}/observe", {}))["changed"] == 0
        events = (await s.ok("GET", f"/{pid}/journal"))["events"]
        assert [e["stage"] for e in reversed(events)] == ["intent", "approval", "queued", "actual", "actual", "actual"]
        assert all(e["source"] and e["at"] for e in events)

    drive(monkeypatch, 77250001, scenario)


def test_a_lost_answer_becomes_unknown_and_is_never_repeated(monkeypatch):
    async def scenario(s):
        pid = await s.project()
        approval = await s.approve(pid)
        s.outcome = {"Новости Москва": asyncio.CancelledError(),
                     "Новости Тверь": {"error": "CHANNELS_TOO_MUCH", "creation_refused": True}}
        op = (await s.ok("POST", f"/{pid}/launch", {"approval_id": approval["id"]}))["operations"][0]["op_id"]
        await s.work(op, crash=True)
        assert (await s.states(pid))[MOSCOW][0] == "unknown"
        await s.work(op)                                                    # очередь возобновила операцию
        states = await s.states(pid)
        assert s.calls.count("Новости Москва") == 1, s.calls
        assert states[MOSCOW][0] == "unknown" and states[TVER] == ("missing", "refused")
        assert states["res:de:berlin/news"] == ("confirmed", "actual")

        plan = (await s.ok("POST", f"/{pid}/view", {}))["plan"]
        by = {c["address"]: c for c in plan["changes"]}
        assert (by[MOSCOW]["action"], by[MOSCOW]["readiness"]) == ("verify", "manual")
        assert by[TVER]["readiness"] == "ready" and by[CHAT]["readiness"] == "waits"
        status, _ = await s.http("POST", f"/{pid}/approve", {"digest": plan["digest"], "addresses": [MOSCOW]})
        assert status == 409

        # Владелец проверил сам: канала нет. Только его решение возвращает ресурс в план.
        await s.ok("POST", f"/{pid}/unbind", {"address": MOSCOW})
        s.outcome = {}
        approval = await s.approve(pid, [MOSCOW])
        op = (await s.ok("POST", f"/{pid}/launch", {"approval_id": approval["id"]}))["operations"][0]["op_id"]
        await s.work(op)
        assert s.calls.count("Новости Москва") == 2 and (await s.states(pid))[MOSCOW][0] == "confirmed"

    drive(monkeypatch, 77250011, scenario)


def test_a_changed_template_edits_the_created_network(monkeypatch):
    async def scenario(s):
        pid = await s.project()
        approval = await s.approve(pid)
        await s.work((await s.ok("POST", f"/{pid}/launch", {"approval_id": approval["id"]}))["operations"][0]["op_id"])
        rows = {r["title"]: r for r in await s.pool.fetch("SELECT * FROM managed_channels WHERE owner_id=$1", s.owner)}
        ids = {t: r["channel_id"] for t, r in rows.items()}
        tg = Card(monkeypatch, **{})
        tg.cards = {r["channel_id"]: {"title": t, "about": r["about"] or "", "username": r["username"] or ""} for t, r in rows.items()}

        design = s.design(defaults={"name": "Город {{CITY_NAME}}", "role": "main"})
        await s.ok("PUT", f"/{pid}", {"base_no": 1, "design": design})
        plan = (await s.ok("POST", f"/{pid}/view", {}))["plan"]
        edits = [c for c in plan["changes"] if c["action"] == "update"]
        assert plan["edits"] == len(edits) == 3 and all(c["readiness"] == "ready" for c in edits)

        # Берлин владелец успел переименовать сам, в Твери Telegram откажет.
        tg.cards[ids["Новости Берлин"]]["title"] = "Моё название"
        tg.fail[ids["Новости Тверь"], "title"] = RuntimeError("CHAT_ADMIN_REQUIRED")
        approval = await s.approve(pid, [c["address"] for c in edits])
        op = (await s.ok("POST", f"/{pid}/launch", {"approval_id": approval["id"]}))["operations"]
        assert (await s.ok("POST", f"/{pid}/launch", {"approval_id": approval["id"]}))["operations"] == op and len(op) == 1
        going = {c["address"]: c for c in (await s.ok("POST", f"/{pid}/view", {}))["plan"]["changes"]}
        assert going[MOSCOW]["readiness"] == "waits"
        assert not tg.sent                                                  # до исполнителя наружу ничего не ушло
        assert (await sync(s, op[0]["op_id"]))["ok"] == 1

        view = await s.ok("POST", f"/{pid}/view", {})
        left = {c["address"]: c for c in view["plan"]["changes"] if c["action"] == "update"}
        assert set(left) == {TVER, "res:de:berlin/news"}
        assert left["res:de:berlin/news"]["fields"][0]["have"] == "Моё название"     # чужая правка цела и видна
        assert tg.cards[ids["Новости Берлин"]]["title"] == "Моё название"
        events = (await s.ok("GET", f"/{pid}/journal"))["events"]
        assert {e["address"]: e["stage"] for e in events if e["detail"].get("want")} == {
            MOSCOW: "actual", TVER: "error", "res:de:berlin/news": "partial"}

        # Повтор той же операции ничего не отправляет второй раз по сделанному.
        tg.fail, before = {}, len(tg.sent)
        assert (await sync(s, op[0]["op_id"]))["ok"] == 2
        assert tg.sent[before:] == [(ids["Новости Тверь"], "title")]

    drive(monkeypatch, 77250121, scenario)


def test_a_lost_answer_to_an_edit_is_unknown_until_checked(monkeypatch):
    async def scenario(s):
        pid = await s.project(places=raw_design()["places"][:1])
        approval = await s.approve(pid)
        await s.work((await s.ok("POST", f"/{pid}/launch", {"approval_id": approval["id"]}))["operations"][0]["op_id"])
        row = await s.pool.fetchrow("SELECT * FROM managed_channels WHERE owner_id=$1", s.owner)
        tg = Card(monkeypatch)
        tg.cards = {row["channel_id"]: {"title": row["title"], "about": "", "username": row["username"]}}
        await s.ok("PUT", f"/{pid}", {"base_no": 1, "design": s.design(
            places=raw_design()["places"][:1], defaults={"name": "Город {{CITY_NAME}}", "role": "main"})})
        approval = await s.approve(pid, [MOSCOW])
        op = (await s.ok("POST", f"/{pid}/launch", {"approval_id": approval["id"]}))["operations"][0]["op_id"]
        tg.blind = {row["channel_id"]}
        assert (await sync(s, op))["failed"] == 1
        last = (await s.ok("GET", f"/{pid}/journal"))["events"][0]
        assert last["stage"] == "unknown" and last["address"] == MOSCOW
        assert await s.pool.fetchval("SELECT title FROM managed_channels WHERE owner_id=$1", s.owner) == "Новости Москва"

        # Свежая проверка читает карточку и закрывает вопрос без новой правки.
        await s.pool.execute("UPDATE managed_channels SET tg_seen_at=now()-interval '60 days', added_at=now()-interval '90 days' WHERE owner_id=$1", s.owner)
        assert (await s.states(pid))[MOSCOW] == ("exists", "stale")
        tg.blind, sent = set(), len(tg.sent)
        check = await s.ok("POST", f"/{pid}/verify", {})
        status, data = await s.http("POST", f"/{pid}/verify", {})
        assert (status, data["code"]) == (409, "in_flight")
        assert (await sync(s, check["op_id"]))["ok"] == 1 and len(tg.sent) == sent
        view = await s.ok("POST", f"/{pid}/view", {})
        assert (await s.states(pid))[MOSCOW] == ("confirmed", "actual")
        assert not [c for c in view["plan"]["changes"] if c["address"] == MOSCOW]
        assert (await s.http("POST", f"/{pid}/verify", {}))[1]["code"] == "nothing_to_verify"
        assert (await s.http("POST", f"/{pid}/verify", {}, uid=s.other))[0] == 404

    drive(monkeypatch, 77250131, scenario)


def test_changed_facts_void_the_approval_and_nothing_starts(monkeypatch):
    async def scenario(s):
        pid = await s.project()
        approval = await s.approve(pid)
        await s.pool.execute("UPDATE tg_accounts SET is_active=FALSE WHERE id=$1", s.accounts[0])
        status, data = await s.http("POST", f"/{pid}/launch", {"approval_id": approval["id"]})
        assert (status, data["code"]) == (409, "plan_changed")
        status, data = await s.http("POST", f"/{pid}/launch", {"approval_id": approval["id"]})
        assert (status, data["code"]) == (409, "approval_void")
        assert await s.pool.fetchval("SELECT count(*) FROM global_presence_plans WHERE owner_id=$1", s.owner) == 0

        # Правка проекта аннулирует подтверждение сразу, не дожидаясь запуска.
        await s.approve(pid)
        design = s.design(overrides={MOSCOW: {"settings": {"name": "Столица"}}})
        assert (await s.ok("PUT", f"/{pid}", {"base_no": 1, "design": design}))["version_no"] == 2
        latest = (await s.ok("POST", f"/{pid}/view", {}))["approval"]
        assert latest["status"] == "void" and "версия 2" in latest["void_reason"]

    drive(monkeypatch, 77250021, scenario)


def test_an_edit_after_launch_cancels_only_what_is_not_queued(monkeypatch):
    from services import operation_bus

    async def scenario(s):
        pid = await s.project()
        approval = await s.approve(pid)
        real = operation_bus.submit
        monkeypatch.setattr(operation_bus, "submit", AsyncMock(side_effect=RuntimeError("очередь недоступна")))
        status, _ = await s.http("POST", f"/{pid}/launch", {"approval_id": approval["id"]})
        assert status >= 500
        assert (await s.states(pid))[MOSCOW] == ("planned", "prepared")
        monkeypatch.setattr(operation_bus, "submit", real)

        design = s.design(overrides={MOSCOW: {"settings": {"name": "Столица"}}})
        await s.ok("PUT", f"/{pid}", {"base_no": 1, "design": design})
        plan_id = await s.pool.fetchval("SELECT id FROM global_presence_plans WHERE owner_id=$1", s.owner)
        assert await s.pool.fetchval("SELECT status FROM global_presence_plans WHERE id=$1", plan_id) == "cancelled"
        # Отменённый план не встаёт в очередь даже мимо экрана проекта.
        with pytest.raises(Exception, match="План отменён"):
            await operation_bus.submit(s.pool, s.owner, "global_presence_channel",
                                       {"plan_id": plan_id, "asset_type": "channel"}, total_items=3,
                                       replay_presence_creation=True)
        assert (await s.ok("POST", f"/{pid}/launch", {"approval_id": approval["id"]}))["operations"] == []
        assert (await s.ok("POST", f"/{pid}/view", {}))["plan"]["counts"]["ready"] == 3

        # А то, что уже в очереди, правка не трогает: это видно, а не скрыто.
        approval = await s.approve(pid)
        op = (await s.ok("POST", f"/{pid}/launch", {"approval_id": approval["id"]}))["operations"][0]["op_id"]
        await s.ok("PUT", f"/{pid}", {"base_no": 2, "design": s.design()})
        assert await s.pool.fetchval("SELECT status FROM operation_queue WHERE id=$1", int(op)) == "pending"
        assert (await s.states(pid))[MOSCOW] == ("planned", "queued")

    drive(monkeypatch, 77250031, scenario)


def test_two_editors_do_not_overwrite_each_other(monkeypatch):
    async def scenario(s):
        pid = await s.project()
        assert await s.project() == pid                                     # повтор создания
        first = s.design(overrides={MOSCOW: {"settings": {"name": "А"}}})
        second = s.design(overrides={MOSCOW: {"settings": {"name": "Б"}}})
        results = await asyncio.gather(*(s.http("PUT", f"/{pid}", {"base_no": 1, "design": d}) for d in (first, second)))
        assert sorted(r[0] for r in results) == [200, 409]
        lost = next(r[1] for r in results if r[0] == 409)
        assert (lost["code"], lost["head_no"]) == ("edit_conflict", 2)
        saved = first if results[0][0] == 200 else second
        repeat = await s.ok("PUT", f"/{pid}", {"base_no": 1, "design": saved})   # ответ потерялся, нажали ещё раз
        assert repeat == {"version_no": 2, "unchanged": True}

        diff = await s.ok("GET", f"/{pid}/compare?from=1&to=2")
        assert [c["address"] for c in diff["changed"]] == [MOSCOW]
        preview = await s.ok("GET", f"/{pid}/restore/1")
        assert preview["irreversible"] == [] and len(preview["changed"]) == 1
        assert (await s.ok("POST", f"/{pid}/restore/1", {"base_no": 2}))["version_no"] == 3
        history = await s.ok("GET", f"/{pid}/versions")
        assert [(v["version_no"], v["restored_from"]) for v in history["versions"]] == [(3, 1), (2, None), (1, None)]
        assert (await s.http("POST", f"/{pid}/restore/1", {"base_no": 2}))[0] == 409

    drive(monkeypatch, 77250041, scenario)


def test_restoring_names_what_it_cannot_undo(monkeypatch):
    async def scenario(s):
        small = s.design()
        small["places"] = small["places"][:1]
        pid = (await s.ok("POST", "/projects", {"name": "Сеть", "design": small, "request_key": f"small-{s.owner}"}))["id"]
        await s.ok("PUT", f"/{pid}", {"base_no": 1, "design": s.design()})
        approval = await s.approve(pid, [TVER])
        op = (await s.ok("POST", f"/{pid}/launch", {"approval_id": approval["id"]}))["operations"][0]["op_id"]
        await s.work(op)
        preview = await s.ok("GET", f"/{pid}/restore/1")
        assert [x["address"] for x in preview["irreversible"]] == [TVER]
        await s.ok("POST", f"/{pid}/restore/1", {"base_no": 2})
        orphans = (await s.ok("POST", f"/{pid}/view", {}))["twin"]["orphans"]
        assert [o["address"] for o in orphans] == [TVER]                    # объект не потерян из виду
        assert (await s.ok("POST", f"/{pid}/observe", {}))["changed"] == 1

    drive(monkeypatch, 77250051, scenario)


def test_existing_objects_join_the_model_without_proof(monkeypatch):
    async def scenario(s):
        pid = await s.project()
        async def channel(owner, number, kind="channel"):
            return await s.pool.fetchval(
                "INSERT INTO managed_channels(owner_id,acc_id,channel_id,title,type,last_drift_check) "
                "VALUES($1,$2,$3,'Старый канал',$4,now()) RETURNING id",
                owner, s.accounts[0], s.owner * 1000 + number, kind)
        mine, foreign, group = await channel(s.owner, 900), await channel(s.other, 901), await channel(s.owner, 902, "megagroup")
        for wrong in (foreign, group):
            assert (await s.http("POST", f"/{pid}/bind", {"address": MOSCOW, "managed_id": wrong}))[0] == 404
        await s.ok("POST", f"/{pid}/bind", {"address": MOSCOW, "managed_id": mine})
        # Метка плановой проверки — ещё не ответ Telegram.
        assert (await s.states(pid))[MOSCOW] == ("exists", "unchecked")
        assert (await s.http("POST", f"/{pid}/bind", {"address": TVER, "managed_id": mine}))[1]["code"] == "already_bound"

        from services import drift_detector
        await drift_detector._reset_gone(s.pool, [mine])
        assert (await s.states(pid))[MOSCOW] == ("confirmed", "actual")
        found = await s.ok("GET", "/objects?kind=channel&q=старый")
        assert [o["id"] for o in found["objects"]] == [mine] and found["total"] == 1

    drive(monkeypatch, 77250061, scenario)


def test_an_old_plan_becomes_a_model_with_its_results(monkeypatch):
    from database import db

    async def scenario(s):
        plan = await db.create_global_presence_plan(
            s.pool, s.owner, "channel", "Старый план", None, {}, {"account_ids": s.accounts}, status="pending")
        await db.create_global_presence_targets(s.pool, plan, [
            {"city": c, "country_code": "RU", "country": "Russia", "planned_name": n, "selected_account_id": s.accounts[0]}
            for c, n in (("Москва", "М1"), ("Москва", "М2"), ("Тверь", "Т1"))])
        await s.pool.execute("UPDATE global_presence_targets SET status='failed', error_message='CHANNELS_TOO_MUCH' "
                             "WHERE plan_id=$1 AND planned_name='М2'", plan)
        body = {"plan_id": plan, "request_key": f"import-{s.owner}"}
        pid = (await s.ok("POST", "/import", body))["id"]
        assert (await s.ok("POST", "/import", body))["id"] == pid
        assert (await s.http("POST", "/import", {**body, "request_key": "another-key"}))[1]["code"] == "already_bound"
        data = await s.ok("POST", f"/{pid}/view", {})
        titles = {n["title"]: n["evidence"]["stage"] for n in data["twin"]["nodes"] if n["level"] == "resource"}
        assert titles == {"М1": "prepared", "М2": "refused", "Т1": "prepared"}

    drive(monkeypatch, 77250071, scenario)


def test_own_question_returns_privacy_refusal_without_model_or_write(monkeypatch):
    from services import ai_gateway
    invoked = []

    async def forbidden(*args, **kwargs):
        invoked.append(args)
        return ai_gateway.AiReply(text="synthetic external result")

    monkeypatch.setattr(ai_gateway, "chat", forbidden)

    async def scenario(s):
        pid = await s.project()
        versions = await s.ok("GET", f"/{pid}/versions")
        journal = await s.ok("GET", f"/{pid}/journal")
        result = await s.ok("POST", f"/{pid}/ask", {"question": "SYNTHETIC_PRIVATE_QUESTION"})
        assert result == {"ok": False, "privacy_blocked": True, "answer": "", "refs": [], "dropped_refs": 0}
        assert (await s.http("POST", f"/{pid}/ask", {"question": "SYNTHETIC_PRIVATE_QUESTION"}, uid=s.other))[0] == 404
        assert (await s.http("POST", f"/{pid}/ask", {"question": ""}))[0] == 400
        assert await s.ok("GET", f"/{pid}/versions") == versions
        assert await s.ok("GET", f"/{pid}/journal") == journal
        assert not invoked and not s.calls

    drive(monkeypatch, 77250115, scenario)


def test_a_neighbour_sees_nothing(monkeypatch):
    async def scenario(s):
        pid = await s.project()
        approval = await s.approve(pid)
        version = await s.ok("GET", f"/{pid}/versions")
        for method, path, body in (
                ("POST", "view", {}), ("POST", "resource", {"address": MOSCOW}), ("POST", "advice", {}), ("POST", "simulate", {}),
                ("POST", "ask", {"question": "что тут?"}), ("GET", "versions", None),
                ("GET", "compare?from=1&to=1", None), ("GET", "restore/1", None),
                ("POST", "restore/1", {"base_no": 1}), ("PUT", "", {"base_no": 1, "design": s.design()}),
                ("POST", "approve", {"digest": approval["digest"], "addresses": [MOSCOW]}),
                ("GET", f"approvals/{approval['id']}", None), ("POST", "launch", {"approval_id": approval["id"]}),
                ("POST", "observe", {}), ("GET", "journal", None), ("POST", "bind", {"address": MOSCOW, "managed_id": 1}),
                ("POST", "unbind", {"address": MOSCOW}), ("DELETE", "", None)):
            status, data = await s.http(method, f"/{pid}/{path}".rstrip("/"), body, uid=s.other)
            assert status == 404, (method, path, status, data)
        assert (await s.http("GET", "/projects", uid=s.other))[1]["projects"] == []
        assert await s.ok("GET", f"/{pid}/versions") == version
        # Чужой аккаунт в роли не становится исполнителем и не раскрывается.
        alien = await s.account("Чужой", s.other)
        design = s.design()
        design["roles"][0]["accounts"] = [alien]
        plan = (await s.ok("POST", f"/{pid}/view", {"design": design}))
        assert str(alien) not in plan["accounts"] and plan["plan"]["counts"]["ready"] == 0

    drive(monkeypatch, 77250081, scenario)


def test_drafts_advice_and_simulation_write_nothing(monkeypatch):
    async def scenario(s):
        pid = await s.project()
        tables = ("geo_project_versions", "geo_project_plans", "geo_project_events", "geo_project_bindings")

        async def rows():
            return [await s.pool.fetchval(f"SELECT count(*) FROM {t} WHERE project_id=$1", pid) for t in tables]

        before = await rows()
        draft = s.design(laws={"max_per_account": 1})
        view = await s.ok("POST", f"/{pid}/view", {"design": draft})
        assert view["plan"]["violations"] and not view["plan"]["can_approve"]
        assert view["draft"]["rules_changed"] and (await s.ok("POST", f"/{pid}/view", {}))["draft"] is None
        one = await s.ok("POST", f"/{pid}/resource", {"address": MOSCOW, "design": draft})
        assert {x["key"]: x["from"] for x in one["settings"]}["username"] == "component:news"
        assert one["result"]["name"] == "Новости Москва" and one["bound"] is False
        advice = await s.ok("POST", f"/{pid}/advice", {"design": draft})
        assert any(f["fixes"] for f in advice["findings"])
        assert len((await s.ok("POST", f"/{pid}/simulate", {}))["scenarios"]) == 7
        assert await rows() == before and s.calls == []
        for bad in ({"design": {"places": "x"}}, {"design": []}):
            status, data = await s.http("POST", f"/{pid}/view", bad)
            assert status == 400 and data["error"]

    drive(monkeypatch, 77250091, scenario)


def test_places_come_from_the_catalogue_or_a_list(monkeypatch):
    async def scenario(s):
        got = (await s.ok("POST", "/places", {"text": "Прага\nБрно"}))["places"]
        assert [p["city"] for p in got] == ["Прага", "Брно"] and len({p["id"] for p in got}) == 2
        assert (await s.http("POST", "/places", {"preset": "нет такого"}))[0] == 400
        view = await s.ok("POST", f"/{await s.project()}/view", {})
        assert len(view["accounts"]) == 2 and "synthetic" not in json.dumps(view)     # сессия наружу не уходит

    drive(monkeypatch, 77250101, scenario)


def test_archiving_hides_the_project_and_voids_its_approval(monkeypatch):
    async def scenario(s):
        pid = await s.project()
        await s.approve(pid)
        await s.ok("DELETE", f"/{pid}")
        assert (await s.http("POST", f"/{pid}/view", {}))[0] == 404
        assert await s.pool.fetchval("SELECT status FROM geo_project_plans WHERE project_id=$1", pid) == "void"
        with pytest.raises(store.NotFound):
            await store.launch(s.pool, s.owner, pid, 1)

    drive(monkeypatch, 77250111, scenario)
