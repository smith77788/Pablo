"""Signed fleet-health API to stored result and actionable notification delivery."""

from __future__ import annotations

import asyncio
import os
from contextlib import contextmanager, suppress
from time import perf_counter
from types import SimpleNamespace
from urllib.parse import urlsplit

import asyncpg
import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="requires disposable PostgreSQL")


@pytest.mark.parametrize(
    "full", [False, True], ids=["quick-feed-only", "full-feed-only"]
)
def test_signed_health_start_notice_does_not_delay_quick_result(monkeypatch, full):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from bot.callbacks import BmCb
    from services import (
        account_health,
        account_manager,
        mini_app_api,
        operation_bus,
        owner_health_hint,
    )
    from services import op_worker as worker
    from services.mini_app_auth import make_token

    assert urlsplit(DSN).hostname in {"127.0.0.1", "localhost", "::1"}
    secret = "1:private-owner-health-notice-fixture"
    for key in ("BOT_TOKEN", "MANAGER_BOT_TOKEN"):
        monkeypatch.setenv(key, secret)
    monkeypatch.setenv("INFRAGRAM_ROLE", "all")
    monkeypatch.setenv("OP_SHARDED_EXECUTOR", "0")
    monkeypatch.setattr(worker, "_POLL_INTERVAL", 1.5)
    monkeypatch.setattr(worker, "_shutting_down", False)
    monkeypatch.setattr(worker, "_active_op_ids", set())
    monkeypatch.setattr(worker, "_active_op_tasks", set())
    monkeypatch.setattr(worker, "_op_started_mono", {})
    monkeypatch.setattr(account_health, "_health_cache", {})
    monkeypatch.setattr(account_manager, "_OWNER_PROXY_POLICY", {})
    monkeypatch.setattr(account_manager, "_OWNER_IPV6_SUBNET", {})
    monkeypatch.setattr(account_manager, "_ACC_TRANSPORT", {})
    owner = 68121410 + int(full)
    messages = []
    probes = []
    start_notice_delay = 2.0

    async def noop(*_args, **_kwargs):
        return None

    def forbidden(*_args, **_kwargs):
        import traceback
        pytest.fail(
            "No live Telegram client may be created by this test\n"
            + "".join(traceback.format_stack(limit=12))
        )

    async def probe(_session, *, _acc, check_spambot):
        assert check_spambot is full
        probes.append(_acc["id"])
        return {
            "status": "active",
            "reason": "fixture known verdict",
            "restriction_checked": True,
        }

    class FakeBot:
        async def send_message(
            self, recipient, message, *, reply_markup=None, **_kwargs
        ):
            assert recipient == owner
            messages.append((message, reply_markup))
            if "принята исполнителем" in message:
                await asyncio.sleep(start_notice_delay)
            return SimpleNamespace(message_id=len(messages))

    monkeypatch.setattr(operation_bus, "_enforce_min_plan", noop)
    monkeypatch.setattr(operation_bus, "_enforce_immunity", noop)
    monkeypatch.setattr(account_manager, "check_account_status_full", probe)
    monkeypatch.setattr(account_manager, "_make_client", forbidden)
    if hasattr(account_manager, "create_client"):
        monkeypatch.setattr(account_manager, "create_client", forbidden)
    # Фоновые циклы прошлых тестов не должны дёргать Telegram мимо probe.
    worker._active_op_ids.clear()
    worker._active_op_tasks.clear()

    async def run():
        monkeypatch.setattr(worker, "_active_lock", asyncio.Lock())
        waiting = asyncio.Event()
        listen = owner_health_hint.listen

        @contextmanager
        def observe_idle(pool):
            with listen(pool) as wake:
                waiting.set()
                yield wake

        monkeypatch.setattr(owner_health_hint, "listen", observe_idle)
        async with asyncpg.create_pool(DSN, min_size=2, max_size=8) as pool:
            await pool.execute(
                "ALTER TABLE platform_users ADD COLUMN IF NOT EXISTS settings_json TEXT"
            )
            await pool.execute("DELETE FROM executor_lease")
            # Этот тест поднимает НАСТОЯЩИЙ цикл воркера, а он разбирает ВСЮ
            # очередь: оставшаяся от соседнего файла в этой же части pending/
            # running-операция была бы подхвачена и упёрлась бы в forbidden
            # `_make_client` («No live Telegram client…»). Чистим перед стартом.
            await pool.execute(
                "DELETE FROM operation_queue WHERE status IN ('pending','running')")
            await pool.execute("INSERT INTO platform_users(user_id) VALUES($1)", owner)
            account = await pool.fetchval(
                "INSERT INTO tg_accounts(owner_id,phone,session_str,is_active,acc_status) "
                "VALUES($1,$2,'synthetic-session',TRUE,'fixture_old_verdict') RETURNING id",
                owner,
                f"synthetic-health-notice:{owner}",
            )
            app = web.Application()
            mini_app_api.setup_routes(app, pool)
            worker.init_op_worker_pool(pool)
            loop_task = asyncio.create_task(worker.run(pool, FakeBot()))
            try:
                async with TestClient(TestServer(app)) as client:
                    await asyncio.wait_for(waiting.wait(), 4)
                    headers = {"Authorization": "Bearer " + make_token(owner, secret)}
                    posted_at = perf_counter()
                    response = await client.post(
                        "/api/miniapp/accounts/check",
                        json={"spambot": full},
                        headers=headers,
                    )
                    doc = await response.json()
                    assert response.status == 200 and doc["ok"] is True, doc
                    assert doc["count"] == 1 and doc["spambot"] is full
                    op = int(doc["op_id"])
                    async with asyncio.timeout(7):
                        while True:
                            receipt = await pool.fetchrow(
                                "SELECT status,done_items,finished_at "
                                "FROM operation_queue WHERE id=$1",
                                op,
                            )
                            if receipt and receipt["finished_at"] is not None:
                                break
                            await asyncio.sleep(0.01)
                    elapsed = perf_counter() - posted_at
                    print(
                        f"full={full}: signed submit to persisted health receipt {elapsed:.3f}s"
                    )
                    assert tuple(receipt)[:2] == ("done", 1)
                    assert probes == [account]
                    assert (
                        await pool.fetchval(
                            "SELECT acc_status FROM tg_accounts WHERE id=$1", account
                        )
                        == "active"
                    )
                    async with asyncio.timeout(4):
                        while not any(
                            f"#{op}</b>" in message
                            and "принята исполнителем" not in message
                            for message, _ in messages
                        ):
                            await asyncio.sleep(0.01)
                    await asyncio.gather(*list(worker._active_op_tasks))
                    feed = await client.get(
                        "/api/miniapp/notifications", headers=headers
                    )
                    feed_doc = await feed.json()
                    assert feed.status == 200, feed_doc
                    linked = [
                        item
                        for item in feed_doc["items"]
                        if item["link"] == {"fn": "openOpDetail", "arg": op}
                    ]
                    assert len(linked) == 2, linked
                    assert "принята исполнителем" in linked[1]["title"], linked
                    assert "принята исполнителем" not in linked[0]["title"], linked
                    assert linked[0]["id"] > linked[1]["id"]
                    detail = await client.get(
                        f"/api/miniapp/operation/{linked[1]['link']['arg']}",
                        headers=headers,
                    )
                    details_doc = await detail.json()
                    assert detail.status == 200 and details_doc["status"] == "done", (
                        details_doc
                    )
                    assert details_doc["operation_id"] == str(op)
                dms = [
                    (message, markup)
                    for message, markup in messages
                    if f"#{op}</b>" in message
                ]
                # «Принята исполнителем» — только лента (решение владельца
                # 23.12.2026), в личку идёт один итог, для полной проверки тоже.
                assert ["принята исполнителем" in message for message, _ in dms] == [False]
                for _, markup in dms:
                    assert any(
                        BmCb.unpack(button.callback_data).action == "op_detail"
                        and BmCb.unpack(button.callback_data).op_id == op
                        for row in markup.inline_keyboard
                        for button in row
                    )
                assert (
                    await pool.fetchval(
                        "SELECT count(*) FROM notification_outbox WHERE user_id=$1",
                        owner,
                    )
                    == 0
                ), "no delayed start may arrive after the terminal message"
                # Стартовое сообщение в личку больше не шлётся ни для какой
                # проверки, поэтому и полная не ждёт медленную отправку.
                assert elapsed < start_notice_delay
            finally:
                loop_task.cancel()
                with suppress(asyncio.CancelledError):
                    await loop_task
                await asyncio.gather(
                    *list(worker._active_op_tasks), return_exceptions=True
                )
                await pool.execute(
                    "DELETE FROM notification_outbox WHERE user_id=$1", owner
                )
                await pool.execute(
                    "DELETE FROM notification_feed WHERE owner_id=$1", owner
                )
                await pool.execute(
                    "DELETE FROM operation_queue WHERE owner_id=$1", owner
                )
                await pool.execute("DELETE FROM tg_accounts WHERE id=$1", account)
                await pool.execute("DELETE FROM platform_users WHERE user_id=$1", owner)
                await pool.execute(
                    "DELETE FROM executor_lease WHERE worker_id=$1", worker._WORKER_ID
                )
                worker.init_op_worker_pool(None)

    asyncio.run(run())
