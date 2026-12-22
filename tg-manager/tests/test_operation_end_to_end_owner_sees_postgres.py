"""Сквозной сценарий операции глазами владельца (S1 + S2).

Жалоба владельца 21.12.2026: операции падают, зависают, данных о них нет.
Здесь на живом Postgres, двойнике клиента Telegram (tests/telegram_double.py)
и подменённом Bot API владелец ставит из мини-аппа инвайт и рассылку ботом на
трёх целях: одна проходит, одна упирается в ограничение Telegram, у одной нет
доступа. Исполнитель их проводит, а тест читает то, что владелец видит:
карточку операции с журналом по целям и отчёт «Сбои операций». Третий сценарий:
исполнитель «умирает» посреди инвайта, отчёт через порог показывает операцию
зависшей, сторож возвращает её в очередь, и она доходит до конца без повторных
приглашений.

Что уже работает, проверяется обычными тестами. Найденные расхождения
(22.12.2026, переданы B в COORDINATION.md) — тестами xfail(strict): когда
расхождение уберут, тест станет зелёным, и отметку xfail надо снять в том же PR.

Данные синтетические: аккаунты двойника, выдуманный токен бота, Bot API не
вызывается по сети.
"""
from __future__ import annotations

import asyncio
import json
import uuid

import asyncpg
import pytest
from aiohttp.test_utils import TestClient, TestServer

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401 (pytest fixture)
from tests.telegram_double import Hold, TelegramDouble
from tests.test_e2e_on_telegram_double_postgres import (
    _api,
    _auth,
    _import,
    _run_queue,
    _run_until,
)

BOT_ID = 880_700
# Формат настоящего токена (цифры:35+ символов), сам токен выдуман.
BOT_TOKEN = f"{BOT_ID}:AAsynthetic_e2e_bot_token_never_used_x"
SUB_OK, SUB_FLOOD, SUB_BLOCKED = 880_7001, 880_7002, 880_7003


@pytest.fixture
def double():
    d = TelegramDouble.install()
    yield d
    d.uninstall()


@pytest.fixture(autouse=True)
def _no_pacing(monkeypatch):
    """Паузы против банов в сценарии не нужны: проверяется путь, а не темп."""
    real = asyncio.sleep

    async def _short(delay=0, result=None):
        return await real(min(float(delay or 0), 0.01), result)
    monkeypatch.setattr(asyncio, "sleep", _short)


def _owner() -> int:
    return 879_000_000_000 + uuid.uuid4().int % 10_000_000


async def _get(http, owner, path):
    r = await http.get(path, headers=_auth(owner))
    body = await r.json()
    assert r.status == 200, (path, r.status, body)
    return body


async def _seen_by_owner(http, owner, op_id) -> dict:
    """Карточка операции, её журнал по целям и отчёт о сбоях за сутки."""
    return {
        "card": await _get(http, owner, f"/api/miniapp/operation/{op_id}"),
        "log": await _get(http, owner, f"/api/miniapp/operation/{op_id}/log"),
        "report": await _get(http, owner, "/api/miniapp/operations/health?days=1"),
    }


def _report_row(report, op_type) -> dict:
    return next(t for t in report["types"] if t["op_type"] == op_type)


# ── Инвайт: успех, закрытая приватность, флуд ───────────────────────────────

async def _invite_scenario(dsn, monkeypatch, double) -> dict:
    owner = _owner()
    acc = double.account("+79990012001", first_name="Инвайтер")
    double.channel("e2e_s12_chat", title="Чат района", megagroup=True)
    double.person("s12_ok")
    double.person("s12_shy", privacy=True)
    double.person("s12_late")
    # Первые два запроса Telegram принимает, на третьем — FloodWait 10 минут.
    acc.fail("InviteToChannelRequest", "FloodWaitError", after=2, seconds=600)
    pool, app = await _api(dsn, monkeypatch)
    try:
        async with TestClient(TestServer(app)) as http:
            ids = await _import(http, pool, owner, [acc])
            r = await http.post("/api/miniapp/mass_invite", headers=_auth(owner), json={
                "group": "@e2e_s12_chat", "source": "import_list",
                "import_list": "@s12_ok\n@s12_shy\n@s12_late", "account_ids": ids,
                "batch_size": 1, "invite_method": "direct", "link_fallback": False,
                "auto_promote": False, "promote_trick": False, "bulk_api": True})
            body = await r.json()
            assert r.status == 200 and body.get("op_id"), body
            op_id = int(body["op_id"])
            await _run_queue(pool)
            seen = await _seen_by_owner(http, owner, op_id)
            seen["rest"] = [dict(x) for x in await pool.fetch(
                "SELECT status, params FROM operation_queue "
                "WHERE owner_id=$1 AND op_type='mass_invite' AND id<>$2", owner, op_id)]
            return seen
    finally:
        await pool.close()


@pytest.mark.asyncio
async def test_invite_card_gives_each_target_its_outcome(migrated_local_dsn, monkeypatch, double):
    seen = await _invite_scenario(migrated_local_dsn, monkeypatch, double)
    card, log, report = seen["card"], seen["log"], seen["report"]

    assert card["status"] == "partial", card["status"]
    rows = {r["target"]: r for r in log["logs"]}
    assert rows["@s12_ok"]["outcome"] == "ok", rows
    assert rows["@s12_shy"]["outcome"] == "privacy_restricted", rows
    assert rows["@s12_shy"]["outcome_label"] == "Закрыл приглашения в настройках", rows
    # Флуд виден владельцу: и код в журнале, и строка истории операции.
    assert any(r["outcome"] == "flood_wait" for r in log["logs"]), log["logs"]
    assert any(h["kind"] == "flood" for h in card["screen"]["history"]), card["screen"]
    # Цель, до которой не дошли из-за флуда, не потеряна: ушла в продолжение.
    assert len(seen["rest"]) == 1 and seen["rest"][0]["status"] == "pending", seen["rest"]
    assert json.loads(seen["rest"][0]["params"])["user_refs"] == ["@s12_late"]
    assert "Осталось 1" in card["summary"], card["summary"]

    row = _report_row(report, "mass_invite")
    assert (row["partial"], row["failed"], row["stuck"]) == (1, 0, 0), row


@pytest.mark.xfail(strict=True, reason=(
    "S1/S2, передано B 22.12.2026: флуд аккаунта пишется в журнал строкой с "
    "целью «account error» (английский текст), и карточка считает его второй "
    "упавшей целью; отложенная на завтра цель в счётчике целей не видна"))
@pytest.mark.asyncio
async def test_invite_card_counts_only_real_targets(migrated_local_dsn, monkeypatch, double):
    seen = await _invite_scenario(migrated_local_dsn, monkeypatch, double)
    targets = [r["target"] for r in seen["log"]["logs"]]
    assert all(t.startswith("@") for t in targets), f"в журнале не цели: {targets}"
    failed = sum(s["n"] for s in seen["card"]["targets"]["states"] if s["key"] == "failed")
    assert failed == 1, f"упала одна цель (@s12_shy), карточка пишет {failed}"


@pytest.mark.xfail(strict=True, reason=(
    "S2, передано B 22.12.2026: в «самых частых ошибках» отчёта стоит сводка "
    "частичной операции («✅ Добавлено…», совет про прокси), а не причины по "
    "целям (приватность, флуд)"))
@pytest.mark.asyncio
async def test_failure_report_names_target_reasons_not_the_summary(
        migrated_local_dsn, monkeypatch, double):
    seen = await _invite_scenario(migrated_local_dsn, monkeypatch, double)
    errors = [e["error"] for e in seen["report"]["errors"]]
    assert errors, seen["report"]
    assert not any("Добавлено" in e for e in errors), errors


# ── Рассылка ботом: доставлено, лимит Telegram, бот заблокирован ─────────────

def _fake_bot_api(monkeypatch) -> list:
    """Bot API без сети: кому слали sendMessage и что ответили."""
    from services import bot_api
    sent: list = []

    async def call(session, token, method, **params):
        if method == "getMe":
            return {"ok": True, "result": {"id": BOT_ID, "is_bot": True,
                                           "username": "e2e_bc_bot", "first_name": "Бот E2E"}}
        if method != "sendMessage":
            return {"ok": True, "result": {}}
        chat = int(params.get("chat_id") or 0)
        sent.append(chat)
        if chat == SUB_FLOOD:
            return {"ok": False, "error_code": 429, "parameters": {"retry_after": 1},
                    "description": "Too Many Requests: retry after 1"}
        if chat == SUB_BLOCKED:
            return {"ok": False, "error_code": 403,
                    "description": "Forbidden: bot was blocked by the user"}
        return {"ok": True, "result": {"message_id": 1}}

    monkeypatch.setattr(bot_api, "_call", call)
    return sent


def _decrypting_broadcaster(monkeypatch) -> None:
    """Подставить расшифровку токена перед стартом рассылки (как делает бот-сторона
    через db._dec_bot_rows): остальную часть пути проверить, не дожидаясь
    исправления P0 в op_drivers/broadcast.py."""
    from services import broadcaster
    from services.token_vault import decrypt_token
    real = broadcaster.start

    def start(pool, session, broadcast_id, token, *a, **kw):
        return real(pool, session, broadcast_id, decrypt_token(token), *a, **kw)
    monkeypatch.setattr(broadcaster, "start", start)


async def _broadcast_scenario(dsn, monkeypatch) -> dict:
    from database import db
    owner = _owner()
    sent = _fake_bot_api(monkeypatch)
    pool, app = await _api(dsn, monkeypatch)
    try:
        assert await db.add_bot(pool, BOT_TOKEN, BOT_ID, "e2e_bc_bot", "Бот E2E", owner) is True
        for uid in (SUB_OK, SUB_FLOOD, SUB_BLOCKED):
            await pool.execute(
                "INSERT INTO bot_users(bot_id, user_id, first_name) VALUES($1, $2, $3)",
                BOT_ID, uid, f"Подписчик {uid}")
        async with TestClient(TestServer(app)) as http:
            r = await http.post("/api/miniapp/broadcast", headers=_auth(owner),
                                json={"bot_id": BOT_ID, "text": "Новость недели"})
            body = await r.json()
            assert r.status == 200 and body.get("op_id"), body
            op_id = int(body["op_id"])
            for _ in range(100):
                await _run_queue(pool)
                st = await pool.fetchval("SELECT status FROM operation_queue WHERE id=$1", op_id)
                if st in ("done", "partial", "failed", "cancelled"):
                    break
                await asyncio.sleep(0.05)
            seen = await _seen_by_owner(http, owner, op_id)
            seen["broadcast"] = dict(await pool.fetchrow(
                "SELECT status, sent_count, failed_count, status_note FROM broadcasts "
                "WHERE id=$1", int(body["broadcast_id"])))
            seen["audience"] = {int(x["user_id"]): bool(x["is_active"]) for x in await pool.fetch(
                "SELECT user_id, is_active FROM bot_users WHERE bot_id=$1", BOT_ID)}
            seen["sent"] = sent
            return seen
    finally:
        await pool.close()


@pytest.mark.xfail(strict=True, reason=(
    "P0, передано B 22.12.2026: _exec_run_broadcast отдаёт рассылке "
    "зашифрованный токен бота (ENC:…), broadcaster отвечает «invalid token "
    "format», и рассылка из мини-аппа не уходит ни одному подписчику"))
@pytest.mark.asyncio
async def test_bot_broadcast_from_the_mini_app_reaches_subscribers(migrated_local_dsn, monkeypatch):
    seen = await _broadcast_scenario(migrated_local_dsn, monkeypatch)
    assert SUB_OK in seen["sent"], f"ни одного sendMessage, итог: {seen['card']['summary']}"
    assert seen["broadcast"]["sent_count"] == 1, seen["broadcast"]


@pytest.mark.asyncio
async def test_bot_broadcast_with_a_readable_token_explains_each_failure(
        migrated_local_dsn, monkeypatch):
    _decrypting_broadcaster(monkeypatch)
    seen = await _broadcast_scenario(migrated_local_dsn, monkeypatch)
    bc = seen["broadcast"]
    assert seen["card"]["status"] == "partial", seen["card"]
    assert (bc["status"], bc["sent_count"], bc["failed_count"]) == ("partial", 1, 2), bc
    note = bc["status_note"] or ""
    assert "заблокировали бота — 1" in note and "лимит Telegram — 1" in note, note
    assert "доставлено 1, не доставлено 2 из 3" in seen["card"]["summary"], seen["card"]["summary"]
    # Заблокировавший бота выведен из аудитории; попавший под лимит — нет.
    assert seen["audience"] == {SUB_OK: True, SUB_FLOOD: True, SUB_BLOCKED: False}, seen["audience"]
    assert seen["sent"].count(SUB_OK) == 1, seen["sent"]
    assert _report_row(seen["report"], "run_broadcast")["partial"] == 1, seen["report"]


@pytest.mark.xfail(strict=True, reason=(
    "S1/R3, передано B 22.12.2026: рассылка ботом не пишет журнал по "
    "подписчикам — карточка показывает «Обработаны без записи по цели 3», а "
    "отчёт о сбоях считает «без итога» 0"))
@pytest.mark.asyncio
async def test_bot_broadcast_card_lists_each_subscriber(migrated_local_dsn, monkeypatch):
    _decrypting_broadcaster(monkeypatch)
    seen = await _broadcast_scenario(migrated_local_dsn, monkeypatch)
    assert len(seen["log"]["logs"]) == 3, seen["card"]["targets"]


# ── Исполнитель умер посреди инвайта ────────────────────────────────────────

async def _dead_executor_scenario(dsn, monkeypatch, double) -> dict:
    from services import op_worker as w

    def fresh_process(worker_id: str):
        monkeypatch.setattr(w, "_active_op_ids", set())
        monkeypatch.setattr(w, "_active_op_tasks", set())
        monkeypatch.setattr(w, "_op_started_mono", {})
        monkeypatch.setattr(w, "_owner_interrupts", {})
        monkeypatch.setattr(w, "_shutting_down", False)
        monkeypatch.setattr(w, "_WORKER_ID", worker_id)

    owner = _owner()
    acc = double.account("+79990012101", first_name="Инвайтер")
    chat = double.channel("e2e_stuck_chat", title="Чат", megagroup=True)
    people = [double.person(f"st_p{i}") for i in range(3)]
    # Первый запрос проходит сразу, на втором исполнитель «умирает».
    passed, dies = Hold(), Hold()
    passed.release()
    acc.holds["InviteToChannelRequest"] = [passed, dies]
    fresh_process("e2e-dying-" + uuid.uuid4().hex[:8])
    pool, app = await _api(dsn, monkeypatch)
    dying_pool = await asyncpg.create_pool(dsn, min_size=1, max_size=4)
    st: dict = {"chat": chat, "people": people, "acc": acc}
    try:
        async with TestClient(TestServer(app)) as http:
            ids = await _import(http, pool, owner, [acc])
            r = await http.post("/api/miniapp/mass_invite", headers=_auth(owner), json={
                "group": "@e2e_stuck_chat", "source": "import_list",
                "import_list": "@st_p0\n@st_p1\n@st_p2", "account_ids": ids,
                "batch_size": 1, "invite_method": "direct", "link_fallback": False,
                "auto_promote": False, "promote_trick": False, "bulk_api": True})
            op_id = int((await r.json())["op_id"])
            await _run_until(dying_pool, dies)
            # Процесс умер: соединения оборваны, задачи сняты без своего finally в базе.
            dying_pool.terminate()
            for t in list(w._active_op_tasks):
                t.cancel()
            await asyncio.gather(*w._active_op_tasks, return_exceptions=True)
            st["just_died"] = await _get(http, owner, "/api/miniapp/operations/health?days=1")

            # Прошло больше порога зависания для инвайта; аренды аккаунта истекли.
            st["limit_s"] = w.stuck_after_s("mass_invite")
            await pool.execute(
                "UPDATE operation_queue SET started_at = now() - make_interval(secs => $2) "
                "WHERE id=$1", op_id, float(st["limit_s"] + 60))
            await pool.execute(
                "UPDATE tg_accounts SET op_lease_until = now() - interval '1 second' "
                "WHERE owner_id=$1", owner)
            st["past_limit"] = await _get(http, owner, "/api/miniapp/operations/health?days=1")

            # Сторож живого процесса возвращает операцию в очередь, она доходит.
            fresh_process("e2e-alive-" + uuid.uuid4().hex[:8])
            dies.release()
            await w._watchdog_stale(pool, None)
            st["after_watchdog"] = await pool.fetchval(
                "SELECT status FROM operation_queue WHERE id=$1", op_id)
            await w.reset_stale_in_operation(pool)
            await _run_queue(pool)
            st.update(await _seen_by_owner(http, owner, op_id))
            return st
    finally:
        for t in list(w._active_op_tasks):
            t.cancel()
        await pool.close()


@pytest.mark.asyncio
async def test_dead_executor_shows_stuck_then_watchdog_finishes_without_double_invites(
        migrated_local_dsn, monkeypatch, double):
    st = await _dead_executor_scenario(migrated_local_dsn, monkeypatch, double)
    assert _report_row(st["just_died"], "mass_invite")["stuck"] == 0, st["just_died"]
    assert _report_row(st["past_limit"], "mass_invite")["stuck"] == 1, st["past_limit"]
    assert st["after_watchdog"] == "pending", st["after_watchdog"]
    assert st["card"]["status"] in ("done", "partial"), st["card"]
    assert _report_row(st["report"], "mass_invite")["stuck"] == 0, st["report"]
    invited = [int(u.id) for n, p in st["acc"].calls if n == "InviteToChannelRequest"
               for u in p["users"]]
    assert len(invited) == len(set(invited)), f"кого-то позвали дважды: {invited}"
    p0 = st["people"][0]
    assert invited.count(p0.id) == 1 and p0.id in double.members[st["chat"].id]


@pytest.mark.xfail(strict=True, reason=(
    "S1/S2, передано B 22.12.2026: цель, на которой умер исполнитель, после "
    "восстановления числится «уже приглашённой» («Пропущено уже приглашённых: "
    "2»), в журнале по ней нет строки, и в «без итога» отчёта она не попадает"))
@pytest.mark.asyncio
async def test_target_in_flight_when_the_executor_died_is_not_called_invited(
        migrated_local_dsn, monkeypatch, double):
    st = await _dead_executor_scenario(migrated_local_dsn, monkeypatch, double)
    rows = {r["target"]: r for r in st["log"]["logs"]}
    assert "@st_p1" in rows, f"по цели в момент обрыва нет строки: {sorted(rows)}"
