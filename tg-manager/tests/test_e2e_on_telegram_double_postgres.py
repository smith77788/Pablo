"""Сквозные сценарии через HTTP API мини-аппа на настоящем Postgres и двойнике
клиента Telegram (ROADMAP R5). Синтетические аккаунты, сети нет."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone

import asyncpg
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401 (pytest fixture)
from tests.telegram_double import TelegramDouble

SECRET = "123456789:synthetic-e2e-double-only"


@pytest.fixture
def double():
    d = TelegramDouble.install()
    yield d
    d.uninstall()


@pytest.fixture(autouse=True)
def _no_pacing(monkeypatch):
    """Паузы между действиями (антидетект-пейсинг) в сценарии не нужны: проверяется
    путь, а не темп. Каждый sleep — короткая настоящая уступка циклу событий."""
    import asyncio
    real = asyncio.sleep

    async def _short(delay=0, result=None):
        return await real(min(float(delay or 0), 0.01), result)
    monkeypatch.setattr(asyncio, "sleep", _short)


@pytest.fixture
def owner():
    return 879000000000 + uuid.uuid4().int % 10_000_000


async def _api(migrated_local_dsn, monkeypatch):
    from services import mini_app_api
    monkeypatch.setattr(mini_app_api, "_bot_token", lambda: SECRET)
    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", "synthetic-e2e-key-" + "x" * 40)
    pool = await asyncpg.create_pool(migrated_local_dsn, min_size=1, max_size=6)
    app = web.Application()
    mini_app_api.setup_routes(app, pool)
    return pool, app


async def _run_queue(pool, *, rounds: int = 20):
    """Один исполнитель: отбор из очереди тем же запросом, что в проде, и ожидание
    запущенных задач. Возвращает, когда очередь владельца пуста или кончились круги."""
    import asyncio
    from services import op_worker as w
    for _ in range(rounds):
        await w._process_pending(pool, None)
        tasks = [t for t in list(w._active_op_tasks) if not t.done()]
        if not tasks:
            break
        await asyncio.wait(tasks, timeout=60)


async def _import(http, pool, owner, accounts) -> list[int]:
    """Аккаунты заводятся тем же путём, что у пользователя: импорт строк сессий."""
    r = await http.post("/api/miniapp/import_sessions", headers=_auth(owner),
                        json={"sessions": "\n".join(a.session for a in accounts)})
    body = await r.json()
    assert r.status == 200 and body["imported"] == len(accounts), body
    rows = await pool.fetch("SELECT id FROM tg_accounts WHERE owner_id=$1 ORDER BY id", owner)
    return [int(x["id"]) for x in rows]


async def _run_until(pool, hold, *, rounds: int = 40):
    """Крутить отбор очереди, пока исполнение не дойдёт до удержанного шага."""
    import asyncio
    from services import op_worker as w
    for _ in range(rounds):
        await w._process_pending(pool, None)
        try:
            await asyncio.wait_for(asyncio.shield(hold.reached.wait()), 0.5)
            return
        except asyncio.TimeoutError:
            continue
    raise AssertionError("исполнение не дошло до удержанного шага")


def _auth(uid):
    from services.mini_app_auth import make_token
    return {"Authorization": "Bearer " + make_token(uid, SECRET)}


@pytest.mark.asyncio
async def test_scenario_1_import_sessions_checks_each_one_on_telegram(
        migrated_local_dsn, monkeypatch, double, owner):
    alive = double.account("+79990001001", first_name="Живой")
    flooded = double.account("+79990001004", first_name="Второй").fail(
        "UpdateProfileRequest", "FloodWaitError", seconds=3600)
    banned = double.account("+79990001002").fail("get_me", "UserDeactivatedBanError")
    dup = double.account("+79990001003").fail("connect", "AuthKeyDuplicatedError")
    pool, app = await _api(migrated_local_dsn, monkeypatch)
    try:
        async with TestClient(TestServer(app)) as http:
            raw = "\n".join(a.session for a in (alive, banned, dup, flooded))
            r = await http.post("/api/miniapp/import_sessions", headers=_auth(owner),
                                json={"sessions": raw})
            body = await r.json()
            print(r.status, body)
            assert r.status == 200
            assert body["imported"] == 2 and body["failed"] == 2, body
            assert "деактивирован" in body["errors"][0], body["errors"]
            rows = await pool.fetch(
                "SELECT id, phone, tg_user_id FROM tg_accounts WHERE owner_id=$1 ORDER BY id", owner)
            assert [r["tg_user_id"] for r in rows] == [alive.user_id, flooded.user_id], rows
            assert double.unknown == [], double.unknown

            # Шаг 2: свой прокси владельца → назначить живому аккаунту.
            acc_id = rows[0]["id"]
            proxy_id = await pool.fetchval(
                "INSERT INTO user_proxies(owner_id, proxy_url) VALUES($1,'socks5://10.255.0.1:1080') "
                "RETURNING id", owner)
            r = await http.post(f"/api/miniapp/account/{acc_id}/proxy", headers=_auth(owner),
                                json={"proxy_id": proxy_id})
            assert r.status == 200, await r.text()

            # Шаг 3: массовое изменение профиля → операция в очереди → исполнитель.
            r = await http.post("/api/miniapp/accounts/bulk_profile", headers=_auth(owner),
                                json={"field": "first_name", "value": "Анна"})
            body = await r.json()
            print("bulk", r.status, body)
            assert r.status == 200 and body.get("ok"), body
            op_id = body["op_id"]
            await _run_queue(pool)
            op = await pool.fetchrow(
                "SELECT status, done_items, total_items, error_msg, result FROM operation_queue WHERE id=$1",
                op_id)
            print("op", dict(op))
            print("calls", alive.calls)
            # Итог честный: один аккаунт изменён, второй упёрся в FloodWait и
            # учтён как сбой, а не как успех и не потерян.
            import json as _json
            res = _json.loads(op["result"])
            assert (res["ok"], res["failed"], res["total"]) == (1, 1, 2), res
            assert op["done_items"] == 2, dict(op)
            assert alive.first_name == "Анна" and flooded.first_name == "Второй"
            # Назначенный прокси дошёл до подключения аккаунта.
            used = [c.kwargs.get("proxy") for c in double.clients
                    if c.session.save() == alive.session and c.kwargs.get("proxy")]
            print("proxies", used)
            assert any("10.255.0.1" in str(p) for p in used), used
            assert double.unknown == [], double.unknown
    finally:
        await pool.close()


def _calls(acc, name):
    return [p for n, p in acc.calls if n == name]


@pytest.mark.asyncio
async def test_scenario_2_channels_with_first_post_skip_a_failing_account(
        migrated_local_dsn, monkeypatch, double, owner):
    good = double.account("+79990002001", first_name="Фабрика")
    full = double.account("+79990002002", first_name="Полный").fail(
        "CreateChannelRequest", "ChannelsTooMuchError")
    helper = double.account("+79990002003", first_name="Помощник", username="helper_e2e")
    pool, app = await _api(migrated_local_dsn, monkeypatch)
    try:
        async with TestClient(TestServer(app)) as http:
            ids = await _import(http, pool, owner, [good, full, helper])
            r = await http.post("/api/miniapp/channels/bulk_create", headers=_auth(owner), json={
                "account_ids": ids[:2], "title": "Новости района", "about": "Описание",
                "channel_count": 1, "name_mode": "none", "first_post": "Первый пост",
            })
            body = await r.json()
            print("create", r.status, body)
            assert r.status == 200 and body.get("ok"), body
            await _run_queue(pool)
            op = await pool.fetchrow(
                "SELECT status, done_items, total_items, error_msg, result FROM operation_queue WHERE id=$1",
                body["op_id"])
            print("op", dict(op))
            print("op", dict(op))
            res = json.loads(op["result"])
            assert (op["status"], res["created"], res["failed"]) == ("partial", 1, 1), res
            # Канал в базе владельца, первый пост ушёл именно в него.
            ch = double.created_channels[0]
            rows = await pool.fetch(
                "SELECT channel_id, acc_id, title FROM managed_channels WHERE owner_id=$1", owner)
            assert [(r["channel_id"], r["acc_id"], r["title"]) for r in rows] == \
                [(ch.id, ids[0], "Новости района")], rows
            posts = _calls(good, "send_message")
            assert [p["message"] for p in posts] == ["Первый пост"]
            assert posts[0]["entity"].channel_id == ch.id
            assert _calls(full, "CreateChannelRequest") == [], "двойник отказал до записи вызова"

            # Шаг 2: третий аккаунт флота — админом канала (немедленный результат).
            r = await http.post(f"/api/miniapp/channel/{ch.id}/promote_one", headers=_auth(owner),
                                json={"account_id": ids[2]})
            body = await r.json()
            assert r.status == 200 and body.get("ok"), body
            edits = _calls(good, "EditAdminRequest")
            assert len(edits) == 1 and edits[0]["user_id"].user_id == helper.user_id, edits
            assert edits[0]["channel"].channel_id == ch.id
            assert edits[0]["admin_rights"].post_messages is True

            # Шаг 3: второй админ не принимает приглашения (приватность) — понятный
            # отказ, а не «назначен» и не 500.
            good.fail("EditAdminRequest", "UserPrivacyRestrictedError", times=1)
            r = await http.post(f"/api/miniapp/channel/{ch.id}/promote_one", headers=_auth(owner),
                                json={"account_id": ids[1]})
            body = await r.json()
            print("promote2", r.status, body)
            assert not body.get("ok") and r.status < 500, body
            assert double.unknown == [], double.unknown
    finally:
        await pool.close()


async def _scenario_4(migrated_local_dsn, monkeypatch, double, owner) -> tuple[list, dict]:
    """Пауза на ходу → возобновление → плановый перезапуск исполнителя (SIGTERM
    деплоя: op_worker.shutdown) посреди шага → новый процесс доводит операцию.
    Возвращает (аккаунты двойника, итоговая строка операции)."""
    import asyncio
    from services import op_worker as w

    accs = [double.account(f"+7999000400{i}", first_name=f"Акк{i}") for i in range(1, 5)]

    def fresh_process(worker_id: str):
        monkeypatch.setattr(w, "_active_op_ids", set())
        monkeypatch.setattr(w, "_active_op_tasks", set())
        monkeypatch.setattr(w, "_op_started_mono", {})
        monkeypatch.setattr(w, "_owner_interrupts", {})
        monkeypatch.setattr(w, "_shutting_down", False)
        monkeypatch.setattr(w, "_WORKER_ID", worker_id)

    async def settle():
        pending = [t for t in (*w._active_op_tasks, *w._owner_interrupt_tasks) if not t.done()]
        if pending:
            await asyncio.wait(pending, timeout=60)

    fresh_process("e2e-first-" + uuid.uuid4().hex[:8])
    pool, app = await _api(migrated_local_dsn, monkeypatch)

    async def status():
        return await pool.fetchrow(
            "SELECT status, done_items, total_items, pause_requested, revive_count, result "
            "FROM operation_queue WHERE id=$1", op_id)

    try:
        async with TestClient(TestServer(app)) as http:
            await _import(http, pool, owner, accs)
            hold2 = accs[1].hold("UpdateProfileRequest")
            r = await http.post("/api/miniapp/accounts/bulk_profile", headers=_auth(owner),
                                json={"field": "about", "value": "Описание после"})
            op_id = (await r.json())["op_id"]

            # 1. Пауза, пока второй аккаунт посреди изменения.
            await _run_until(pool, hold2)
            r = await http.post(f"/api/miniapp/operation/{op_id}/pause", headers=_auth(owner))
            body = await r.json()
            assert r.status == 200 and body.get("pause_requested"), body
            # Остановку применяет цикл исполнителя на ближайшем такте (run →
            # _enforce_owner_stops); здесь цикла нет, такт делаем сами.
            assert await w._enforce_owner_stops(pool) == {"pause": [op_id]}
            hold2.release()
            await settle()
            st = await status()
            assert st["status"] == "paused", dict(st)
            # Первый изменён; второй снят на шаге (запрос в Telegram не ушёл).
            assert [len(_calls(a, "UpdateProfileRequest")) for a in accs] == [1, 0, 0, 0]

            # 2. Возобновление, и посреди третьего аккаунта — деплой (SIGTERM).
            hold3 = accs[2].hold("UpdateProfileRequest")
            r = await http.post(f"/api/miniapp/operation/{op_id}/resume", headers=_auth(owner))
            assert r.status == 200, await r.text()
            await _run_until(pool, hold3)
            down = await w.shutdown(pool, grace_s=0.2)
            assert down["requeued"] == 1, down
            st = await status()
            assert st["status"] == "pending", dict(st)
            # Задача снята, третий не изменён, четвёртый не тронут.
            assert accs[2].about == "" and not _calls(accs[3], "UpdateProfileRequest")

            # 3. Новый процесс: пустые реестры, разбор при старте, доводка.
            fresh_process("e2e-restarted-" + uuid.uuid4().hex[:8])
            await w.reset_stale_in_operation(pool)
            await w._reset_stale_running(pool, None)
            await _run_queue(pool)
            st = await status()
            assert double.unknown == [], double.unknown
            return accs, dict(st)
    finally:
        for t in list(w._active_op_tasks):
            t.cancel()
        await pool.close()


@pytest.mark.asyncio
async def test_scenario_4_pause_resume_and_executor_restart_mid_operation(
        migrated_local_dsn, monkeypatch, double, owner):
    accs, st = await _scenario_4(migrated_local_dsn, monkeypatch, double, owner)
    assert st["status"] == "done" and st["done_items"] == 4, st
    assert all(a.about == "Описание после" for a in accs)
    # Плановый перезапуск не тратит бюджет живучести (иначе три деплоя за
    # долгую операцию делают её «ядовитой»): op_worker.shutdown.
    assert (st["revive_count"] or 0) == 0, st


@pytest.mark.xfail(strict=True, reason=(
    "Дефект (передан B, COORDINATION.md Q → B): bulk_update_profile не ведёт журнал "
    "целей — после паузы и после перезапуска исполнителя проход начинается заново и "
    "повторно шлёт изменение уже изменённым аккаунтам. Когда починят — тест станет "
    "XPASS и упадёт: снимите отметку xfail."))
@pytest.mark.asyncio
async def test_scenario_4_no_account_is_changed_twice(
        migrated_local_dsn, monkeypatch, double, owner):
    accs, _ = await _scenario_4(migrated_local_dsn, monkeypatch, double, owner)
    assert [len(_calls(a, "UpdateProfileRequest")) for a in accs] == [1, 1, 1, 1]


@pytest.mark.asyncio
async def test_scenario_5_tdata_export_pauses_the_account(
        migrated_local_dsn, monkeypatch, double, owner):
    """Выгрузка tdata: без кода Infragram — отказ с записью в журнал; с кодом —
    архив владельцу в чат с ботом, аккаунт на паузе и больше не берётся в
    операции (один ключ с двух адресов Telegram отзывает навсегда)."""
    import io
    import zipfile

    import aiogram

    sent_docs: list[tuple[int, bytes, str]] = []

    class _Session:
        async def close(self):
            return None

    class _Bot:  # бот владельца: вместо сети — запись отправленного
        def __init__(self, token, *a, **k):
            self.session = _Session()

        async def send_document(self, chat_id, document, caption="", **k):
            sent_docs.append((int(chat_id), bytes(document.data), caption))
    monkeypatch.setattr(aiogram, "Bot", _Bot)

    exported = double.account("+79990005001", first_name="Выгружаемый")
    other = double.account("+79990005002", first_name="Остаётся")
    pool, app = await _api(migrated_local_dsn, monkeypatch)
    try:
        from services import owner_sessions
        from services.mini_app_auth import make_token
        sid = await owner_sessions.open_session(pool, owner, "telegram", {"fp": "e2e-device"}, notify=False)
        assert sid
        hdr = {"Authorization": "Bearer " + make_token(owner, SECRET, sid=sid)}
        async with TestClient(TestServer(app)) as http:
            ids = await _import(http, pool, owner, [exported, other])
            url = f"/api/miniapp/account/{ids[0]}/action/export_tdata"

            # 1. Кода нет — отказ, и попытка в журнале.
            r = await http.post(url, headers=hdr, json={"pause": True})
            body = await r.json()
            assert r.status == 403 and body.get("need_pin_setup"), body
            assert not sent_docs

            # 2. Код поставлен (и этим сеансом подтверждён) — выгрузка.
            r = await http.post("/api/miniapp/owner/guard/set", headers=hdr, json={"pin": "2468"})
            assert r.status == 200 and (await r.json()).get("ok"), await r.text()
            r = await http.post(url, headers=hdr, json={"pause": True})
            body = await r.json()
            print("export", r.status, {k: v for k, v in body.items() if k != "zip_b64"})
            assert r.status == 200, body
            assert body.get("paused") is True and body.get("sent") is True, body
            assert len(sent_docs) == 1 and sent_docs[0][0] == owner
            with zipfile.ZipFile(io.BytesIO(sent_docs[0][1])) as z:
                names = z.namelist()
            assert any(n.startswith("tdata/") for n in names), names

            audit = await pool.fetch(
                "SELECT result FROM operation_audit WHERE owner_id=$1 AND action='tdata_export' "
                "ORDER BY id", owner)
            print("audit", [a["result"] for a in audit])
            assert [a["result"] for a in audit] == ["denied", "success"], audit
            assert await pool.fetchval("SELECT is_active FROM tg_accounts WHERE id=$1", ids[0]) is False

            # 3. Массовая операция больше не трогает выгруженный аккаунт.
            r = await http.post("/api/miniapp/accounts/bulk_profile", headers=hdr,
                                json={"field": "about", "value": "После выгрузки"})
            body = await r.json()
            assert r.status == 200 and body.get("total") == 1, body
            await _run_queue(pool)
            assert _calls(exported, "UpdateProfileRequest") == []
            assert other.about == "После выгрузки"
            assert double.unknown == [], double.unknown
    finally:
        await pool.close()



async def _invite(http, owner, account_id, targets):
    """Инвайт в чат так, как его запускает Mini App: свой список целей, один
    аккаунт, батч одним запросом. Режимы в обход ограничений Telegram
    (промоут-трюк, ссылка в личку, автоадминка) выключены."""
    r = await http.post("/api/miniapp/mass_invite", headers=_auth(owner), json={
        "group": "@e2e_invite_chat", "source": "import_list",
        "import_list": "\n".join(targets), "account_ids": [account_id],
        "batch_size": 3, "invite_method": "direct", "link_fallback": False,
        "auto_promote": False, "promote_trick": False, "bulk_api": True,
    })
    body = await r.json()
    assert r.status == 200 and body.get("op_id"), body
    return body["op_id"]


async def _journal(http, owner, op_id) -> dict:
    r = await http.get(f"/api/miniapp/operation/{op_id}/log", headers=_auth(owner))
    body = await r.json()
    assert r.status == 200, body
    return body


def _invited(acc) -> list[int]:
    """Кого аккаунт звал в запросах InviteToChannelRequest, по порядку."""
    return [int(u.id) for p in _calls(acc, "InviteToChannelRequest") for u in p["users"]]


async def _scenario_3(migrated_local_dsn, monkeypatch, double, owner) -> dict:
    first = double.account("+79990003001", first_name="Инвайтер")
    second = double.account("+79990003002", first_name="Запасной")
    chat = double.channel("e2e_invite_chat", title="Чат района", megagroup=True)
    p = [double.person(f"e2e_p{i}") for i in range(6)]
    shy = double.person("e2e_shy", privacy=True)
    refused = double.person("e2e_refused")
    # @e2e_ghost в Telegram нет: username свободен.
    targets = ["@e2e_p0", "@e2e_ghost", "@e2e_shy", "@e2e_p1", "@e2e_p2", "@e2e_p3",
               "@e2e_refused", "@e2e_p4", "@e2e_p5"]
    # Первый батч Telegram принимает, на втором ограничивает аккаунт (PeerFlood).
    first.fail("InviteToChannelRequest", "PeerFloodError", after=1)
    pool, app = await _api(migrated_local_dsn, monkeypatch)
    st: dict = {"first": first, "second": second, "chat": chat, "p": p, "shy": shy,
                "refused": refused}
    try:
        async with TestClient(TestServer(app)) as http:
            ids = await _import(http, pool, owner, [first, second])
            st["ids"] = ids
            # Человек просил его не приглашать — владелец внёс его в реестр.
            r = await http.post("/api/miniapp/invite/optout/add", headers=_auth(owner),
                                json={"targets": ["@e2e_refused"], "reason": "просил не звать"})
            assert r.status == 200 and (await r.json())["added_count"] == 1

            # Шаг 1: инвайт первым аккаунтом, посреди — PeerFlood.
            st["continuation_started_at"] = await pool.fetchval("SELECT clock_timestamp()")
            op1 = await _invite(http, owner, ids[0], targets)
            await _run_queue(pool)
            st["continuation_finished_at"] = await pool.fetchval("SELECT clock_timestamp()")
            st["op1"] = dict(await pool.fetchrow(
                "SELECT status, result FROM operation_queue WHERE id=$1", op1))
            st["j1"] = await _journal(http, owner, op1)
            st["rest"] = [dict(r) for r in await pool.fetch(
                "SELECT id, status, params, scheduled_for, scheduled_for - now() AS wait "
                "FROM operation_queue WHERE owner_id=$1 AND op_type='mass_invite' AND id<>$2",
                owner, op1)]

            # Шаг 2: владелец не ждёт продолжения и повторяет тот же список
            # вторым аккаунтом — уйти должен только остаток.
            op2 = await _invite(http, owner, ids[1], targets)
            await _run_queue(pool)
            st["op2"] = dict(await pool.fetchrow(
                "SELECT status, result FROM operation_queue WHERE id=$1", op2))
            st["j2"] = await _journal(http, owner, op2)

            # Шаг 3: наступил срок автоматического продолжения первой операции.
            st["calls_before_rest"] = len(_invited(first)) + len(_invited(second))
            if st["rest"]:
                await pool.execute("UPDATE operation_queue SET scheduled_for=now() WHERE id=$1",
                                   st["rest"][0]["id"])
                await _run_queue(pool)
                st["rest_after"] = dict(await pool.fetchrow(
                    "SELECT status, result FROM operation_queue WHERE id=$1", st["rest"][0]["id"]))
            st["calls_after_rest"] = len(_invited(first)) + len(_invited(second))
    finally:
        await pool.close()
    return st


def _rows(journal) -> dict[str, dict]:
    return {r["target"]: r for r in journal["logs"]}


def _assert_continuation_date(rest, started_at, finished_at):
    """Лимиты обновляются в полночь UTC, а не через 12 часов после прогона.

    Если сам прогон пересёк полночь, допустим следующий день от любой его
    границы. Время остаётся точным: 00:10 UTC, без произвольного интервала.
    """
    expected = {
        (stamp.astimezone(timezone.utc) + timedelta(days=1)).replace(
            hour=0, minute=10, second=0, microsecond=0)
        for stamp in (started_at, finished_at)
    }
    assert rest["status"] == "pending", rest
    assert rest["scheduled_for"] in expected, rest


@pytest.mark.parametrize("hour", [0, 12, 18, 23])
def test_continuation_date_is_next_utc_day_at_any_hour(hour):
    start = datetime(2026, 12, 17, hour, 31, tzinfo=timezone.utc)
    scheduled = datetime(2026, 12, 18, 0, 10, tzinfo=timezone.utc)
    _assert_continuation_date(
        {"status": "pending", "scheduled_for": scheduled}, start, start)


@pytest.mark.parametrize("day", [18, 19])
def test_continuation_date_allows_a_run_crossing_utc_midnight(day):
    start = datetime(2026, 12, 17, 23, 59, 59, tzinfo=timezone.utc)
    end = datetime(2026, 12, 18, 0, 0, 1, tzinfo=timezone.utc)
    _assert_continuation_date(
        {"status": "pending", "scheduled_for": datetime(
            2026, 12, day, 0, 10, tzinfo=timezone.utc)}, start, end)


def test_continuation_date_uses_utc_instead_of_local_day():
    start = datetime(2026, 12, 18, 1, 31, tzinfo=timezone(timedelta(hours=3)))
    _assert_continuation_date(
        {"status": "pending", "scheduled_for": datetime(
            2026, 12, 18, 0, 10, tzinfo=timezone.utc)}, start, start)


@pytest.mark.parametrize("bad", [
    datetime(2026, 12, 17, 18, 31, tzinfo=timezone.utc),
    datetime(2026, 12, 18, 0, 0, tzinfo=timezone.utc),
    datetime(2026, 12, 18, 12, 10, tzinfo=timezone.utc),
    datetime(2026, 12, 19, 0, 10, tzinfo=timezone.utc),
])
def test_continuation_date_rejects_wrong_day_or_time(bad):
    start = datetime(2026, 12, 17, 18, 31, tzinfo=timezone.utc)
    with pytest.raises(AssertionError):
        _assert_continuation_date(
            {"status": "pending", "scheduled_for": bad}, start, start)


@pytest.mark.asyncio
async def test_scenario_3_invite_per_row_results_then_retry_only_the_remainder(
        migrated_local_dsn, monkeypatch, double, owner):
    st = await _scenario_3(migrated_local_dsn, monkeypatch, double, owner)
    first, second, chat, p, shy, refused = (st[k] for k in
                                            ("first", "second", "chat", "p", "shy", "refused"))

    # Итог первой операции честный: один добавлен, двое не добавлены,
    # пятеро не тронуты и не записаны ни в успех, ни в ошибку.
    res1 = json.loads(st["op1"]["result"])
    assert st["op1"]["status"] == "partial", st["op1"]
    assert (res1["ok"], res1["failed"], res1["left"]) == (1, 2, 5), res1
    assert "реестра «не приглашать»: 1" in res1["summary"], res1["summary"]

    # Построчно: по каждой тронутой цели своя строка со своим исходом.
    rows = _rows(st["j1"])
    assert rows["@e2e_p0"]["status"] == "ok", rows
    assert rows["@e2e_ghost"]["status"] == "error" and "нет в Telegram" in rows["@e2e_ghost"]["message"]
    assert rows["@e2e_shy"]["status"] == "error" and "privacy" in rows["@e2e_shy"]["message"]
    assert any("peer flood" in r["message"] for r in st["j1"]["logs"]), st["j1"]["logs"]
    untouched = {"@e2e_p1", "@e2e_p2", "@e2e_p3", "@e2e_p4", "@e2e_p5", "@e2e_refused"}
    assert not untouched & set(rows), rows

    # Остаток ушёл в продолжение, а не потерян: ровно пятеро нетронутых, на
    # тот же аккаунт и не раньше, чем закончится его ограничение по дням.
    assert len(st["rest"]) == 1, st["rest"]
    rest = st["rest"][0]
    rest_params = json.loads(rest["params"])
    _assert_continuation_date(
        rest, st["continuation_started_at"], st["continuation_finished_at"])
    assert rest_params["user_refs"] == ["@e2e_p1", "@e2e_p2", "@e2e_p3", "@e2e_p4", "@e2e_p5"]
    assert rest_params["account_ids"] == [st["ids"][0]]

    # Повтор тем же списком другим аккаунтом зовёт только остаток: p0 уже в
    # чате, @e2e_ghost в Telegram нет, отказавшийся — в реестре.
    res2 = json.loads(st["op2"]["result"])
    assert res2["ok"] == 5, res2
    assert [r["target"] for r in st["j2"]["logs"] if r["status"] == "ok"] == \
        ["@e2e_p1", "@e2e_p2", "@e2e_p3", "@e2e_p4", "@e2e_p5"], st["j2"]["logs"]
    assert p[0].id not in _invited(second), _invited(second)

    # Чат: каждый добавлен ровно один раз; закрытый приватностью и
    # отказавшийся — нет. Отказавшегося ни разу даже не пытались звать.
    assert double.members[chat.id] == [x.id for x in p], double.members[chat.id]
    assert shy.id not in double.members[chat.id]
    assert refused.id not in _invited(first) + _invited(second)

    # Продолжение в свой срок никого не зовёт второй раз.
    assert st["calls_after_rest"] == st["calls_before_rest"], st.get("rest_after")
    assert st["rest_after"]["status"] == "done", st["rest_after"]
    assert double.unknown == [], double.unknown


@pytest.mark.asyncio
async def test_scenario_3_journal_gives_each_failed_target_its_reason_code(
        migrated_local_dsn, monkeypatch, double, owner):
    st = await _scenario_3(migrated_local_dsn, monkeypatch, double, owner)
    codes = {o["code"]: o["n"] for o in st["j1"]["outcomes"]}
    assert codes == {"ok": 1, "not_found": 1, "privacy_restricted": 1, "peer_flood": 1}, codes
