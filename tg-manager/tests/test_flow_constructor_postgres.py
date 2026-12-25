"""«🧩 Конструктор» на живой базе: цепочка проходит, а сбой не бывает тихим.

Заглушка пула не исполняет SQL, поэтому здесь — настоящий Postgres:
прогон от запуска до последнего узла, ветка условия, пауза, сбой узла с
предупреждением владельцу (не чаще раза в час), запуск по завершению
операции без повторов и пропущенный из-за предела запуск, который виден в
истории цепочки, а не только в журнале сервера.
"""
from __future__ import annotations

import asyncio
import json
import os
from types import SimpleNamespace

import pytest

from services import flow_engine as fe
from services import flow_runtime as fr

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 993577

_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


async def _cleanup(p):
    await p.execute("DELETE FROM flow_runs WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM flow_definitions WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM operation_queue WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM notification_settings WHERE user_id=$1", OWNER)
    await p.execute("DELETE FROM automation_cursors WHERE consumer=$1", fr._OPS_CURSOR)


@pytest.fixture(scope="module")
def pool():
    if not DSN:
        pytest.skip("нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")
    import asyncpg

    async def _mk():
        return await asyncpg.create_pool(DSN, min_size=1, max_size=4)

    try:
        p = _run(_mk())
    except Exception as exc:
        pytest.skip(f"Postgres по INFRAGRAM_TEST_DSN недоступен: {str(exc)[:120]}")
    _run(_cleanup(p))
    yield p
    _run(_cleanup(p))
    _run(p.close())


class _Bot:
    """Бот Infragram: запоминает, что ушло владельцу."""

    def __init__(self):
        self.sent: list[str] = []

    async def send_message(self, chat_id, text, **kw):
        self.sent.append(str(text))
        return SimpleNamespace(message_id=len(self.sent), chat=SimpleNamespace(id=chat_id))


def _n(nid, ntype, **params):
    return {"id": nid, "type": ntype, "x": 0, "y": 0, "params": params}


async def _flow(p, nodes, edges, name="Проверка"):
    graph = fe.validate_graph({"nodes": nodes, "edges": edges})
    fid = await p.fetchval(
        """INSERT INTO flow_definitions (owner_id, name, graph, is_active)
           VALUES ($1, $2, $3::jsonb, TRUE) RETURNING id""",
        OWNER, name, json.dumps(graph))
    return {"id": fid, "owner_id": OWNER, "graph": graph}


async def _drive(p, bot, rid, rounds=5):
    for _ in range(rounds):
        row = await p.fetchrow(
            """UPDATE flow_runs SET claimed_until = now() + interval '2 minutes'
                WHERE id=$1 AND status IN ('running', 'waiting') AND next_run_at <= now()
                RETURNING *""", rid)
        if not row:
            break
        await fr.advance(p, None, bot, dict(row))
    return dict(await p.fetchrow("SELECT * FROM flow_runs WHERE id=$1", rid))


def test_a_chain_runs_from_trigger_to_the_last_node(pool):
    async def go():
        bot = _Bot()
        flow = await _flow(pool, [
            _n("n1", "trigger.manual"),
            _n("n2", "logic.set", name="sum", value="{{event.amount}}"),
            _n("n3", "logic.if", value="{{vars.sum}}", op="gt", compare="1000"),
            _n("n4", "act.notify", text="Крупный заказ на {{vars.sum}}"),
            _n("n5", "act.notify", text="Мелкий заказ"),
        ], [{"from": "n1", "to": "n2"}, {"from": "n2", "to": "n3"},
            {"from": "n3", "out": "yes", "to": "n4"}, {"from": "n3", "out": "no", "to": "n5"}])
        rid = await fr.start_run(pool, flow, "n1", fr.initial_ctx("manual", {"amount": 1500}),
                                 kind="test", is_test=True)
        run = await _drive(pool, bot, rid)
        log = json.loads(run["node_log"]) if isinstance(run["node_log"], str) else run["node_log"]
        assert run["status"] == "done", run["error"]
        assert [e["node"] for e in log] == ["n1", "n2", "n3", "n4"]
        assert all(e["status"] == "ok" for e in log)
        assert any("Крупный заказ на 1500" in t for t in bot.sent)
    _run(go())


def test_a_pause_waits_and_then_goes_on(pool):
    async def go():
        flow = await _flow(pool, [
            _n("n1", "trigger.manual"), _n("n2", "logic.delay", minutes=5),
            _n("n3", "logic.set", name="x", value="1"),
        ], [{"from": "n1", "to": "n2"}, {"from": "n2", "to": "n3"}])
        rid = await fr.start_run(pool, flow, "n1", fr.initial_ctx("manual", {}),
                                 kind="test", is_test=True)
        run = await _drive(pool, None, rid)
        assert run["status"] == "waiting"
        assert run["next_run_at"] > await pool.fetchval("SELECT now() + interval '4 minutes'")
        await pool.execute(
            """UPDATE flow_runs SET next_run_at=now(),
                      queue='[{"node": "n3", "at": null}]'::jsonb WHERE id=$1""", rid)
        run = await _drive(pool, None, rid)
        assert run["status"] == "done", run["error"]
    _run(go())


def test_a_failing_automatic_run_warns_the_owner_once_an_hour(pool):
    async def go():
        bot = _Bot()
        await pool.execute(
            """INSERT INTO notification_settings (user_id, leads) VALUES ($1, FALSE)
               ON CONFLICT (user_id) DO UPDATE SET leads = FALSE""", OWNER)
        flow = await _flow(pool, [
            _n("n1", "trigger.event", event="order.created"),
            _n("n2", "act.notify", text="Новый заказ"),
        ], [{"from": "n1", "to": "n2"}], name="Заказы")
        r1 = await fr.start_run(pool, flow, "n1", fr.initial_ctx("order.created", {}),
                                kind="event", trigger_event_id=1)
        run = await _drive(pool, bot, r1)
        assert run["status"] == "failed"
        assert "выключены в настройках" in run["error"]
        alerts = [t for t in bot.sent if "остановилась с ошибкой" in t]
        assert len(alerts) == 1 and "Заказы" not in alerts[0] and "выключены в настройках" not in alerts[0]
        r2 = await fr.start_run(pool, flow, "n1", fr.initial_ctx("order.created", {}),
                                kind="event", trigger_event_id=2)
        await _drive(pool, bot, r2)
        assert len([t for t in bot.sent if "остановилась с ошибкой" in t]) == 1
        await pool.execute("DELETE FROM notification_settings WHERE user_id=$1", OWNER)
    _run(go())


def test_a_finished_operation_starts_the_chain_once(pool):
    async def go():
        await _flow(pool, [
            _n("n1", "trigger.operation", op_type="mass_invite", outcome="problem"),
            _n("n2", "logic.set", name="x", value="{{event.op_name}}"),
        ], [{"from": "n1", "to": "n2"}], name="После инвайта")
        db_ms = int(await pool.fetchval("SELECT (extract(epoch FROM now()) * 1000)::bigint"))
        # Первый проход только ставит курсор.
        assert await fr.scan_operations(pool, now_ms=db_ms - 10 * 60_000) == 0
        op_id = await pool.fetchval(
            """INSERT INTO operation_queue (owner_id, op_type, status, label, total_items,
                                            done_items, error_msg, finished_at)
               VALUES ($1, 'mass_invite', 'partial', 'Инвайт в клуб', 10, 4, 'FloodWait',
                       now() - interval '2 minutes') RETURNING id""", OWNER)
        assert await fr.scan_operations(pool, now_ms=db_ms - 60_000) == 1
        row = await pool.fetchrow(
            "SELECT trigger_kind, trigger_event_id, ctx FROM flow_runs "
            "WHERE owner_id=$1 AND trigger_kind='operation'", OWNER)
        ctx = json.loads(row["ctx"]) if isinstance(row["ctx"], str) else row["ctx"]
        assert row["trigger_event_id"] == op_id
        assert ctx["event"]["op_name"] == "Массовый инвайт участников в группы" and ctx["event"]["done"] == 4
        assert "Инвайт в клуб" not in json.dumps(ctx, ensure_ascii=False)
        assert "FloodWait" not in json.dumps(ctx)
        assert ctx["operation_privacy_version"] == 1
        # Повторный проход по тому же окну не запускает цепочку второй раз.
        await pool.execute("UPDATE automation_cursors SET last_id=$2 WHERE consumer=$1",
                           fr._OPS_CURSOR, db_ms - 10 * 60_000)
        await fr.scan_operations(pool, now_ms=db_ms - 60_000)
        assert await pool.fetchval(
            "SELECT count(*) FROM flow_runs WHERE owner_id=$1 AND trigger_kind='operation'",
            OWNER) == 1
    _run(go())


def test_a_launch_cut_by_the_limit_is_seen_in_history(pool, monkeypatch):
    async def go():
        monkeypatch.setattr(fr, "_RUNS_PER_WINDOW", 1)
        flow = await _flow(pool, [
            _n("n1", "trigger.event", event="message.received"),
            _n("n2", "logic.set", name="x", value="1"),
        ], [{"from": "n1", "to": "n2"}], name="Часто")
        assert await fr.start_run(pool, flow, "n1", fr.initial_ctx("message.received", {}),
                                  kind="event", trigger_event_id=10)
        for ev in (11, 12, 13):
            assert await fr.start_run(pool, flow, "n1", fr.initial_ctx("message.received", {}),
                                      kind="event", trigger_event_id=ev) is None
        rows = await pool.fetch(
            "SELECT status, error FROM flow_runs WHERE flow_id=$1 AND steps=0", flow["id"])
        assert len(rows) == 1
        assert rows[0]["status"] == "failed" and "слишком часто" in rows[0]["error"]
    _run(go())
