"""Нагрузка и восстановление очереди операций (ROADMAP R6).

N владельцев × M операций × K аккаунтов на двойнике Telegram и настоящем
Postgres. Посреди работы исполнитель «умирает»: связь процесса с базой рвётся
(pool.terminate), его задачи снимаются, свои аренды он не отпускает. Новый
процесс поднимается с пустыми реестрами и доводит очередь.

Проверяется: ни одна операция не потеряна и не закончена дважды, ни одно
вступление не выполнено повторно после записанного успеха, нет зависших аренд
и вечных running. Замеры: p50/p95 захвата операции, задержка цикла событий,
занятость пула соединений — пороги ниже.

Обычный прогон CI — малая нагрузка (быстрая проверка, что стенд жив). Полная —
INFRAGRAM_LOAD=1 (вручную или ночью, .github/workflows/queue-load.yml).
Синтетические аккаунты, сети нет.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
import uuid

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401 (pytest fixture)
from tests.telegram_double import TelegramDouble
from tests.test_e2e_on_telegram_double_postgres import SECRET, _auth

FULL = os.getenv("INFRAGRAM_LOAD") == "1"
OWNERS = int(os.getenv("INFRAGRAM_LOAD_OWNERS", "6" if FULL else "2"))
OPS = int(os.getenv("INFRAGRAM_LOAD_OPS", "3" if FULL else "2"))
ACCS = int(os.getenv("INFRAGRAM_LOAD_ACCS", "4" if FULL else "2"))
LINKS = 3
POOL = 10
# Пороги взяты с запасом от замеров (TEST_RESULTS.md, R6): p95 захвата 0,9–1,6 с,
# худшая задержка цикла 25–145 мс.
CLAIM_P95_S = 10.0
LOOP_LAG_MAX_MS = 1000.0


@pytest.fixture
def double():
    d = TelegramDouble.install()
    yield d
    d.uninstall()


@pytest.fixture(autouse=True)
def _no_pacing(monkeypatch):
    real = asyncio.sleep

    async def _short(delay=0, result=None):
        return await real(min(float(delay or 0), 0.01), result)
    monkeypatch.setattr(asyncio, "sleep", _short)


class _Probe:
    """Замеры по ходу прогона: задержка цикла событий, занятость пулов,
    момент первого захвата каждой операции."""

    def __init__(self, pool):
        self.pool = pool
        self.pools: list = []
        self.lag_ms: list[float] = []
        self.busy: list[int] = []
        self.first_running: dict[int, float] = {}
        self.claimers: dict[int, set] = {}
        self._task = None

    async def _run(self):
        import asyncio as _a
        loop = _a.get_running_loop()
        while True:
            t0 = loop.time()
            fut = loop.create_future()
            loop.call_later(0.02, lambda: fut.done() or fut.set_result(None))
            await fut
            self.lag_ms.append(max(0.0, (loop.time() - t0 - 0.02) * 1000))
            busy = 0
            for p in self.pools:
                try:
                    busy += p.get_size() - p.get_idle_size()
                except Exception:
                    pass
            self.busy.append(busy)
            try:
                rows = await self.pool.fetch(
                    "SELECT id, claimed_by FROM operation_queue WHERE status='running'")
            except Exception:
                continue
            now = time.monotonic()
            for r in rows:
                self.first_running.setdefault(int(r["id"]), now)
                self.claimers.setdefault(int(r["id"]), set()).add(r["claimed_by"])

    def start(self):
        self._task = asyncio.get_running_loop().create_task(self._run())

    async def stop(self):
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass


def _pct(xs, q):
    xs = sorted(xs)
    if not xs:
        return 0.0
    return xs[min(len(xs) - 1, int(round(q * (len(xs) - 1))))]


@pytest.mark.asyncio
async def test_queue_survives_a_killed_executor_under_load(migrated_local_dsn, monkeypatch, double):
    from services import mini_app_api
    from services import op_worker as w

    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: SECRET)
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", "synthetic-load-key-" + "x" * 40)

    def fresh_process(worker_id: str):
        monkeypatch.setattr(w, "_active_op_ids", set())
        monkeypatch.setattr(w, "_active_op_tasks", set())
        monkeypatch.setattr(w, "_op_started_mono", {})
        monkeypatch.setattr(w, "_owner_interrupts", {})
        monkeypatch.setattr(w, "_shutting_down", False)
        monkeypatch.setattr(w, "_WORKER_ID", worker_id)


    owners = [879100000000 + uuid.uuid4().int % 10_000_000 + i * 10_000_000 for i in range(OWNERS)]
    accounts = {o: [double.account(f"+7998{i:03d}{j:04d}"[:12], first_name=f"Н{i}А{j}")
                    for j in range(ACCS)] for i, o in enumerate(owners)}
    channels = {}
    api_pool = await asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=6)
    app = web.Application()
    mini_app_api.setup_routes(app, api_pool)
    probe = _Probe(api_pool)
    op_ids: dict[int, list[str]] = {}
    t_submit: dict[int, float] = {}
    try:
        async with TestClient(TestServer(app)) as http:
            # Владельцы заводят аккаунты и ставят операции вступления.
            acc_ids = {}
            for o in owners:
                r = await http.post("/api/miniapp/import_sessions", headers=_auth(o),
                                    json={"sessions": "\n".join(a.session for a in accounts[o])})
                body = await r.json()
                assert r.status == 200 and body["imported"] == ACCS, body
                acc_ids[o] = [int(x["id"]) for x in await api_pool.fetch(
                    "SELECT id FROM tg_accounts WHERE owner_id=$1 ORDER BY id", o)]
            for o in owners:
                for m in range(OPS):
                    links = []
                    for k in range(LINKS):
                        name = f"load_{o % 100000}_{m}_{k}"
                        channels[name] = double.channel(name, megagroup=True)
                        links.append("@" + name)
                    r = await http.post("/api/miniapp/channels/bulk_join", headers=_auth(o),
                                        json={"targets": links, "account_ids": acc_ids[o],
                                              "delay_mode": "smart"})
                    body = await r.json()
                    assert r.status == 200 and body.get("op_id"), body
                    op_ids[int(body["op_id"])] = links
                    t_submit[int(body["op_id"])] = time.monotonic()
            assert len(op_ids) == OWNERS * OPS

            # Первый процесс: свой пул, крутит очередь, пока не наберётся
            # половина вступлений, — и умирает.
            dead_id = "load-first-" + uuid.uuid4().hex[:8]
            fresh_process(dead_id)
            dead_pool = await asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=POOL)
            probe.pools = [dead_pool]
            probe.start()
            w.init_op_worker_pool(dead_pool)
            total_joins = OWNERS * OPS * ACCS * LINKS

            def joins():
                return sum(1 for a in double.accounts.values() for n, _ in a.calls
                           if n in ("JoinChannelRequest", "ImportChatInviteRequest"))
            t0 = time.monotonic()
            while joins() < total_joins // 2 and time.monotonic() - t0 < 120:
                await w._process_pending(dead_pool, None)
                await asyncio.sleep(0)
                await asyncio.get_running_loop().run_in_executor(None, time.sleep, 0.02)
            killed_at = joins()
            assert 0 < killed_at < total_joins, "падение должно прийтись на середину работы"
            dead_pool.terminate()
            for t in list(w._active_op_tasks):
                t.cancel()
            await asyncio.gather(*w._active_op_tasks, return_exceptions=True)
            # Мёртвый процесс аренды не продлевает: через _LEASE_TTL_S они истекут
            # сами. Ждать 15 минут тест не может — переводим часы аренд.
            held_by_dead = await api_pool.fetchval(
                "SELECT count(*) FROM tg_accounts WHERE op_lease_owner=$1 AND in_operation", dead_id)
            await api_pool.execute(
                "UPDATE tg_accounts SET op_lease_until = now() - interval '1 second' "
                "WHERE op_lease_owner=$1", dead_id)

            # Новый процесс с пустыми реестрами.
            fresh_process("load-second-" + uuid.uuid4().hex[:8])
            pool2 = await asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=POOL)
            probe.pools = [pool2]
            w.init_op_worker_pool(pool2)
            await w.reset_stale_in_operation(pool2)
            await w._reset_stale_running(pool2, None)
            t1 = time.monotonic()
            clock_moves = 0
            left = None
            while time.monotonic() - t1 < 240:
                await w._process_pending(pool2, None)
                tasks = [t for t in list(w._active_op_tasks) if not t.done()]
                if tasks:
                    await asyncio.wait(tasks, timeout=5)
                    continue
                left = await pool2.fetchval(
                    "SELECT count(*) FROM operation_queue WHERE id = ANY($1::bigint[]) "
                    "AND status NOT IN ('done','partial','failed','cancelled')", list(op_ids))
                if not left:
                    break
                # Операция, отложенная потому, что аккаунты владельца были заняты
                # соседней, честно ждёт свой срок (минуты). Переводим часы
                # очереди, как и часы аренд выше.
                moved = await pool2.execute(
                    "UPDATE operation_queue SET scheduled_for = now() "
                    "WHERE id = ANY($1::bigint[]) AND status='pending' AND scheduled_for > now()",
                    list(op_ids))
                clock_moves += int(moved.split()[-1])
            await probe.stop()

            rows = await pool2.fetch(
                "SELECT id, status, result FROM operation_queue "
                "WHERE id = ANY($1::bigint[]) ORDER BY id", list(op_ids))
            stuck = await pool2.fetchval(
                "SELECT count(*) FROM tg_accounts WHERE owner_id = ANY($1::bigint[]) AND in_operation",
                owners)
            lease = await pool2.fetchval("SELECT count(*) FROM executor_lease")
            per: dict = {}
            for a in double.accounts.values():
                for n, p in a.calls:
                    if n in ("JoinChannelRequest", "ImportChatInviteRequest"):
                        ch = p.get("channel")
                        key = (a.session, getattr(ch, "id", None) or getattr(ch, "channel_id", None))
                        per[key] = per.get(key, 0) + 1
            lat = [probe.first_running[i] - t_submit[i] for i in op_ids if i in probe.first_running]
            metrics = {
                "owners": OWNERS, "ops": len(op_ids), "accounts": OWNERS * ACCS,
                "joins_total": joins(), "joins_expected": total_joins,
                "killed_at_join": killed_at, "leases_held_by_dead": held_by_dead,
                "clock_moves": clock_moves,
                "claim_p50_s": round(_pct(lat, .5), 3), "claim_p95_s": round(_pct(lat, .95), 3),
                "loop_lag_p95_ms": round(_pct(probe.lag_ms, .95), 2),
                "loop_lag_max_ms": round(max(probe.lag_ms or [0]), 1),
                "pool_busy_max": max(probe.busy or [0]), "pool_max_size": POOL,
            }
            print("R6 metrics", json.dumps(metrics, ensure_ascii=False))
            report = os.getenv("INFRAGRAM_LOAD_REPORT")
            if report:
                with open(report, "w", encoding="utf-8") as fh:
                    json.dump(metrics, fh, ensure_ascii=False, indent=1)

            # 1. Ни одна операция не потеряна: все дошли до конца, и все целиком.
            assert not left, f"после падения исполнителя не доведены операции: {left}"
            bad = [(r["id"], r["status"], (r["result"] or "")[:160]) for r in rows
                   if r["status"] != "done"]
            assert not bad, f"операции закончились не полностью: {bad}"
            for r in rows:
                res = json.loads(r["result"])
                assert res["ok"] == res["total"] == ACCS * LINKS, (r["id"], res)
            # 2. Ни одно вступление не повторено: ровно одно на пару
            #    (аккаунт, чат), и каждый аккаунт в каждом своём чате.
            repeated = {k: v for k, v in per.items() if v > 1}
            # Повтор возможен только в окне падения: Telegram вступление выполнил,
            # а процесс умер раньше, чем записал успех. Повтор ПОСЛЕ записанного
            # успеха — дефект: исполнитель обязан пропустить закрытую цель.
            acc_by_tg = {int(r["tg_user_id"]): int(r["id"]) for r in await pool2.fetch(
                "SELECT id, tg_user_id FROM tg_accounts WHERE owner_id = ANY($1::bigint[]) "
                "AND tg_user_id IS NOT NULL", owners)}
            link_by_ch = {ch.id: "@" + name for name, ch in channels.items()}
            after_success, after_log_only, window = [], [], []
            for (sess, ch_id), n in repeated.items():
                acc_id = acc_by_tg[double.accounts[sess].user_id]
                link = link_by_ch[ch_id]
                audited = await pool2.fetchval(
                    "SELECT count(*) FROM operation_audit WHERE account_id=$1 AND target=$2 "
                    "AND action='join' AND result='success'", acc_id, link)
                logged = await pool2.fetchval(
                    "SELECT count(*) FROM operation_log WHERE acc_id=$1 AND target=$2 AND status='ok'",
                    acc_id, link)
                item = (acc_id, link, n, audited, logged)
                if audited >= n:
                    after_success.append(item)
                elif logged >= n:
                    after_log_only.append(item)
                else:
                    window.append(item)
            metrics["rejoins_crash_window"] = len(window)
            metrics["rejoins_after_journal_ok"] = len(after_log_only)
            print("R6 repeats", json.dumps(metrics, ensure_ascii=False))
            if report:
                with open(report, "w", encoding="utf-8") as fh:
                    json.dump(metrics, fh, ensure_ascii=False, indent=1)
            assert not after_success, (
                "вступление повторено после записанного успеха (аккаунт, ссылка, раз, "
                f"успехов в аудите, ok в журнале): {after_success}")
            assert len(repeated) <= 1 + OWNERS * ACCS // 4, (
                f"слишком много повторов для одного падения: {window + after_log_only}")
            assert joins() - total_joins == sum(v - 1 for v in repeated.values())
            for links in op_ids.values():
                for link in links:
                    ch = channels[link[1:]]
                    assert len(double.members[ch.id]) == ACCS, link
            # 3. Нет зависших аренд и вечных running.
            assert stuck == 0, "аккаунты остались в in_operation"
            assert lease == 0, "осталась аренда исполнителя"
            # 4. Пороги. Паузы выключены, поэтому это время самой очереди.
            assert metrics["claim_p95_s"] < CLAIM_P95_S, metrics
            assert metrics["loop_lag_max_ms"] < LOOP_LAG_MAX_MS, metrics
            assert metrics["pool_busy_max"] <= POOL, metrics
    finally:
        for t in list(w._active_op_tasks):
            t.cancel()
        await api_pool.close()


@pytest.mark.asyncio
@pytest.mark.xfail(strict=True, reason=(
    "дефект для потока B (COORDINATION, Q → B 17.12): completed_account_targets "
    "читает только operation_audit, а журнал operation_log пишется раньше аудита "
    "и уже несёт acc_id; падение между двумя записями даёт повторный joinChannel"))
async def test_resume_skips_a_join_already_journaled_ok(migrated_local_dsn, monkeypatch, double):
    """Окно падения из нагрузочного прогона, воспроизведённое точно: строка
    журнала «ok, joined» с аккаунтом уже записана, строки аудита ещё нет
    (процесс умер между ними). Повторный прогон операции не должен второй раз
    вступать этим аккаунтом в эту ссылку."""
    from services import mini_app_api
    from services import op_worker as w

    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: SECRET)
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", "synthetic-load-key-" + "x" * 40)
    monkeypatch.setattr(w, "_active_op_ids", set())
    monkeypatch.setattr(w, "_active_op_tasks", set())
    owner = 879000000000 + uuid.uuid4().int % 10_000_000
    acc = double.account("+79970000001", first_name="Журнал")
    chans = [double.channel(f"journal_{owner % 100000}_{k}", megagroup=True) for k in range(2)]
    links = ["@" + c.username for c in chans]
    pool = await asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=POOL)
    app = web.Application()
    mini_app_api.setup_routes(app, pool)
    try:
        async with TestClient(TestServer(app)) as http:
            r = await http.post("/api/miniapp/import_sessions", headers=_auth(owner),
                                json={"sessions": acc.session})
            assert r.status == 200 and (await r.json())["imported"] == 1
            acc_id = int(await pool.fetchval("SELECT id FROM tg_accounts WHERE owner_id=$1", owner))
            r = await http.post("/api/miniapp/channels/bulk_join", headers=_auth(owner),
                                json={"targets": links, "account_ids": [acc_id], "delay_mode": "smart"})
            op_id = int((await r.json())["op_id"])
            # Прошлый прогон: вступление в первую ссылку выполнено и записано
            # в журнал, до аудита процесс не дожил.
            double.members[chans[0].id].append(acc.user_id)
            await pool.execute(
                "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id) "
                "VALUES($1, 1, $2, 'ok', 'joined', $3)", op_id, links[0], acc_id)
            w.init_op_worker_pool(pool)
            t0 = time.monotonic()
            while time.monotonic() - t0 < 60:
                await w._process_pending(pool, None)
                tasks = [t for t in list(w._active_op_tasks) if not t.done()]
                if tasks:
                    await asyncio.wait(tasks, timeout=5)
                if await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1",
                                       op_id) in ("done", "partial", "failed"):
                    break
            assert await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1", op_id) == "done"
            joined = [getattr(p.get("channel"), "id", None) or getattr(p.get("channel"), "channel_id", None)
                      for n, p in acc.calls if n == "JoinChannelRequest"]
            assert chans[1].id in joined, "вторая ссылка должна быть пройдена"
            assert chans[0].id not in joined, (
                "повторный joinChannel в ссылку, вступление в которую уже записано в журнал")
    finally:
        for t in list(w._active_op_tasks):
            t.cancel()
        await pool.close()
