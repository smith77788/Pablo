"""S1, остаток: у каждого типа операции — проверка журнала с кодом итога на живой базе.

ROADMAP S1: все фоновые движки идут через очередь операций с журналом итога,
и остаётся «Postgres-тест на каждый тип операции». Здесь две части.

1. Сценарии через настоящие маршруты мини-аппа, живой Postgres и двойник
   клиента Telegram (tests/telegram_double.py) для типов, которые двойник умеет
   исполнять. По каждой цели в журнале операции должна быть своя строка с
   записанным кодом итога, и этот код должен быть известен outcome_codes:
   иначе карточка операции и отчёт «Сбои операций» не скажут, что произошло.
   Неудачная цель проверяется тоже: у неё свой код, а не общий «сбой».

2. Сторож покрытия. Каждый тип из op_worker.dispatch_table() лежит ровно в
   одном списке: проверен здесь, проверен другим Postgres-тестом (файл назван
   и упоминает тип и итог) или ещё не проверен. Новый тип без проверки
   журнала сторож не пропустит, а список непроверенных только убывает:
   добавили тест — перенесите тип и уменьшите счётчик.

Данные синтетические: аккаунты двойника, сети нет.
"""
from __future__ import annotations

import asyncio
import os
import re
import uuid

import pytest
from aiohttp.test_utils import TestClient, TestServer

from tests.isolated_migrated_pg import migrated_local_dsn  # noqa: F401 (pytest fixture)
from tests.telegram_double import TelegramDouble, tl_type
from tests.test_e2e_on_telegram_double_postgres import _api, _auth, _import, _run_queue

HERE = os.path.dirname(os.path.abspath(__file__))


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


# ── 1. Сценарии ──────────────────────────────────────────────────────────────

# тип → (маршрут, тело запроса по id аккаунтов, состоит ли аккаунт в чатах,
#        ожидаемые {цель: код итога})
SCENARIOS = {
    "parse_audience": (
        "/api/miniapp/parser/submit",
        lambda ids: {"source_ref": "@s1_src", "parse_type": "members", "limit": 50},
        False, {"s1_src": "ok"}),
    "bulk_join": (
        "/api/miniapp/channels/bulk_join",
        lambda ids: {"links": ["@s1_a", "@s1_ghost"], "account_ids": ids},
        False, {"@s1_a": "ok", "@s1_ghost": "not_found"}),
    "bulk_leave": (
        "/api/miniapp/channels/bulk_leave",
        lambda ids: {"channels": ["@s1_a", "@s1_b"], "account_ids": ids},
        True, {"@s1_a": "ok", "@s1_b": "ok"}),
    "leave_all_chats": (
        "/api/miniapp/account/{id}/action/leave_all", None,
        True, {"@s1_a": "ok", "@s1_b": "ok", "@s1_src": "ok"}),
    "read_all_dialogs": (
        "/api/miniapp/account/{id}/action/read_all", None,
        True, {"@s1_a": "ok", "@s1_b": "ok", "@s1_src": "ok"}),
    "scan_owned_resources": (
        "/api/miniapp/account/{id}/action/scan", None,
        True, {"S1 Проба": "skipped_dedup"}),
    "bulk_update_profile": (
        "/api/miniapp/accounts/bulk_profile",
        lambda ids: {"field": "about", "value": "Описание S1"},
        False, {"S1 Проба · #1": "ok"}),
    "delete_private_dialogs": (
        "/api/miniapp/account/{id}/action/delete_pm", None,
        False, {"@s1_dm1": "ok", "@s1_dm2": "ok"}),
    "pin_last_post": (
        "/api/miniapp/channel/{a}/pin", None,
        True, {"{a}": "ok"}),
}

# Сценарии, где у аккаунта есть личные переписки: два собеседника и
# «Избранное» (сам себе) — его операция не трогает и в журнал не пишет.
WITH_PRIVATE = {"delete_private_dialogs"}


async def _run_scenario(dsn, monkeypatch, double, op_type, *, broken_dialogs=False) -> dict:
    path, body, member, _ = SCENARIOS[op_type]
    owner = 879_000_000_000 + uuid.uuid4().int % 10_000_000
    acc = double.account("+7999014" + str(uuid.uuid4().int % 10_000).zfill(4),
                         first_name="S1 Проба")
    a = double.channel("s1_a", title="Чат A", megagroup=True)
    b = double.channel("s1_b", title="Чат B", megagroup=True)
    src = double.channel("s1_src", title="Источник", megagroup=True)
    double.members[src.id] = [double.person(f"s1_p{i}").id for i in range(3)]
    if member:
        for ch in (a, b, src):
            double.members[ch.id].append(acc.user_id)
    if op_type in WITH_PRIVATE:
        double.private[acc.user_id] = [double.person("s1_dm1"), double.person("s1_dm2"),
                                       acc.user()]
    if broken_dialogs:
        acc.fail("get_dialogs", "ConnectionError")
    if op_type == "pin_last_post":
        # Канал, которым аккаунт управляет: два поста, закрепить надо последний.
        double.posts[a.id] = [tl_type("Message")(id=41, message="старый"),
                              tl_type("Message")(id=42, message="новый")]
    pool, app = await _api(dsn, monkeypatch)
    try:
        async with TestClient(TestServer(app)) as http:
            ids = await _import(http, pool, owner, [acc])
            if op_type == "pin_last_post":
                await pool.execute(
                    "INSERT INTO managed_channels(owner_id, acc_id, channel_id, title, username) "
                    "VALUES($1, $2, $3, 'Чат A', 's1_a')", owner, ids[0], a.id)
                await pool.execute("UPDATE managed_channels SET access_hash=1 "
                                   "WHERE owner_id=$1 AND channel_id=$2", owner, a.id)
            path = path.replace("{a}", str(a.id))
            r = await http.post(path.replace("{id}", str(ids[0])), headers=_auth(owner),
                                json=body(ids) if body else {})
            sent = await r.json()
            assert r.status == 200 and sent.get("op_id"), sent
            op_id = int(sent["op_id"])
            await _run_queue(pool)
            op = dict(await pool.fetchrow(
                "SELECT op_type, status, result FROM operation_queue WHERE id=$1", op_id))
            rows = [dict(x) for x in await pool.fetch(
                "SELECT target, status, outcome, message FROM operation_log "
                "WHERE op_id=$1 ORDER BY id", op_id)]
            card = await (await http.get(f"/api/miniapp/operation/{op_id}",
                                         headers=_auth(owner))).json()
            return {"op": op, "rows": rows, "card": card, "unknown": list(double.unknown),
                    "a": a.id, "pinned": dict(double.pinned)}
    finally:
        await pool.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("op_type", sorted(SCENARIOS))
async def test_each_target_gets_a_journal_row_with_a_known_outcome(
        migrated_local_dsn, monkeypatch, double, op_type):
    from services import outcome_codes
    st = await _run_scenario(migrated_local_dsn, monkeypatch, double, op_type)
    expected = {k.replace("{a}", str(st["a"])): v for k, v in SCENARIOS[op_type][3].items()}
    assert st["op"]["op_type"] == op_type, st["op"]
    assert st["op"]["status"] in ("done", "partial"), st["op"]
    assert st["unknown"] == [], f"двойник не знает вызовов: {st['unknown']}"
    # «started» — отметка намерения перед необратимым вызовом (по ней сверка
    # после обрыва), итога у неё нет по смыслу. За ней обязана идти строка с
    # итогом по той же цели.
    final = [r for r in st["rows"] if r["status"] != "started"]
    for r in st["rows"]:
        if r["status"] == "started":
            assert any(f["target"] == r["target"] for f in final), (
                f"{op_type}: намерение без итога {r}")
    got = {r["target"]: r["outcome"] for r in final}
    assert got == expected, f"{op_type}: журнал {st['rows']}"
    known = set(outcome_codes.BY_CODE)
    for r in final:
        assert r["outcome"] in known, f"{op_type}: неизвестный код итога {r}"
    if op_type == "pin_last_post":
        assert st["pinned"] == {st["a"]: 42}, "закрепить надо последний пост"


@pytest.mark.xfail(strict=True, reason=(
    "S1, передано B 28.12.2026: скан ресурсов аккаунта, у которого диалоги не "
    "прочитались (сеть), пишет в журнал ошибку, но операция закрывается «done» "
    "— карточка говорит владельцу, что всё прошло"))
@pytest.mark.asyncio
async def test_a_scan_whose_only_account_failed_is_not_done(migrated_local_dsn, monkeypatch, double):
    st = await _run_scenario(migrated_local_dsn, monkeypatch, double,
                             "scan_owned_resources", broken_dialogs=True)
    assert [r["outcome"] for r in st["rows"]] == ["error"], st["rows"]
    assert st["op"]["status"] in ("failed", "partial"), st["op"]


# ── 2. Сторож покрытия ───────────────────────────────────────────────────────

COVERED_HERE = frozenset(SCENARIOS)

# Тип → Postgres-тест, который его гоняет и читает журнал с итогом. Список
# собран 28.12.2026 по файлам, где есть живая база, тип и итог; при переносе
# типа сюда проверьте, что тест действительно читает журнал этого типа.
COVERED_ELSEWHERE = {
    "bulk_post_chans": "test_restriction_cleanup_postgres.py",
    "bulk_seo_apply": "test_retry_and_dead_letter_e2e_postgres.py",
    "chat_warmup": "test_operation_health_report_postgres.py",
    "check_owned_restrictions": "test_dispatch_attempt_fence_postgres.py",
    "contacts_sync": "test_a_partial_outcome_reaches_the_mini_app.py",
    "content_mesh": "test_operation_health_report_postgres.py",
    "deploy_network": "test_mini_app_operation_timing.py",
    "dm_campaign": "test_dm_username_recipients_on_a_live_database_postgres.py",
    "farm_create": "test_farm_first_admission_privacy_postgres.py",
    "farm_tend": "test_farm_ai_optout_postgres.py",
    "find_contact": "test_retry_and_dead_letter_e2e_postgres.py",
    "global_presence_group": "test_geo_worker_recount_postgres.py",
    "instagram_campaign": "test_instagram_campaign_management_postgres.py",
    "instagram_sync": "test_instagram_sync_postgres.py",
    "network_broadcast": "test_a_launched_broadcast_is_not_an_outcome_postgres.py",
    "quick_post": "test_restriction_cleanup_postgres.py",
    "reclassify_channels": "test_mini_app_operation_timing.py",
    "resource_activity": "test_quiet_background_runs_fold_in_the_operation_list_postgres.py",
    "run_broadcast": "test_a_stopped_broadcast_does_not_resurrect_postgres.py",
}

# Типы без Postgres-проверки журнала. Список только убывает: добавили тест —
# перенесите тип в COVERED_ELSEWHERE и уменьшите NOT_YET_TOTAL.
NOT_YET_COVERED = frozenset({
    "account_warmup", "ad_intel_scan", "ai_comment", "auto_register", "boost_bot_starts",
    "boost_reactions", "boost_stories", "boost_subscribers", "boost_views", "bot_factory",
    "bulk_bot_edit", "bulk_bot_profile", "bulk_bot_profile_rollback", "bulk_chan_exec",
    "bulk_create_channels", "bulk_dm_adhoc", "bulk_edit_channels", "bulk_post_to_channel",
    "bulk_set_profile", "business_bot_connect", "channel_add", "channel_import_all",
    "check_accounts_health", "check_bot_geoban", "check_channel_rankings", "clone_adapt",
    "clone_adapt_rollback", "community_add_channel", "community_club_invites", "community_core",
    "community_create_group", "community_deploy", "community_liven", "community_publish",
    "community_set_staff", "compliance_scan", "connect_discovered_bots", "contacts_import",
    "contacts_push", "content_clone", "create_channel", "create_chatlist_folder",
    "create_group", "crosspost_run", "delete_contacts",
    "direct_invite", "enable_bot_settings_b2b", "enable_bot_to_bot", "entity_analysis",
    "farm_transfer", "geo_sync", "gift_scan", "gift_transfer", "global_presence_bot",
    "global_presence_channel", "global_presence_full_package", "global_presence_package",
    "gp_bulk_apply", "group_announce", "group_import_all", "mass_invite", "mass_publish",
    "mass_report", "niche_growth_post", "niche_presence", "niche_scan", "osint_search",
    "phone_check", "profile_setter", "promote_all_admins",
    "promote_presence_pack", "reg_check", "report_peer", "scan_owned_bots", "scheduled_fill",
    "seed_presence_pack", "self_promo_blast", "strike",
})
NOT_YET_TOTAL = 78


def _dispatch_types() -> set[str]:
    from services import op_worker
    return set(op_worker.dispatch_table())


def test_every_operation_type_is_in_exactly_one_list():
    lists = {"здесь": COVERED_HERE, "в другом тесте": set(COVERED_ELSEWHERE),
             "ещё не проверен": NOT_YET_COVERED}
    seen: dict[str, list[str]] = {}
    for name, items in lists.items():
        for t in items:
            seen.setdefault(t, []).append(name)
    twice = {t: v for t, v in seen.items() if len(v) > 1}
    assert not twice, f"тип в двух списках: {twice}"
    types = _dispatch_types()
    missing = sorted(types - set(seen))
    assert not missing, (
        f"новые типы операций без проверки журнала: {missing}. Добавьте Postgres-тест "
        "«действие → строка журнала с кодом итога» и внесите тип в COVERED_ELSEWHERE.")
    gone = sorted(set(seen) - types)
    assert not gone, f"типов уже нет в исполнителе, уберите из списков: {gone}"


def test_named_tests_exist_and_read_the_journal_of_their_type():
    bad = []
    for op_type, name in sorted(COVERED_ELSEWHERE.items()):
        path = os.path.join(HERE, name)
        if not os.path.exists(path):
            bad.append(f"{op_type}: нет файла {name}")
            continue
        src = open(path, encoding="utf-8").read()
        if not re.search(r"[\'\"]" + re.escape(op_type) + r"[\'\"]", src):
            bad.append(f"{op_type}: {name} не упоминает тип")
        if "outcome" not in src:
            bad.append(f"{op_type}: {name} не проверяет итог")
        if "INFRAGRAM_TEST_DSN" not in src and "migrated_local_dsn" not in src:
            bad.append(f"{op_type}: {name} идёт без живой базы")
    assert not bad, "\n".join(bad)


def test_the_list_of_unchecked_types_only_shrinks():
    assert len(NOT_YET_COVERED) == NOT_YET_TOTAL, (
        f"непроверенных типов {len(NOT_YET_COVERED)}, счётчик {NOT_YET_TOTAL}: "
        "добавили проверку — уменьшите NOT_YET_TOTAL")
