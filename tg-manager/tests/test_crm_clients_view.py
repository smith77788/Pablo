"""CRM «Клиенты»: этап и сделка видны в списке, срез по воронке, карточка.

Жалоба владельца 19.12.2026: CRM «галимая». Что было по факту:

* в строке клиента — только имя и теги; на каком этапе человек и сколько
  в сделке, видно было, лишь открыв его карточку, а затем ещё и отдельный
  экран «Сделка и напоминания»;
* вкладка «Клиенты» показывала весь справочник: срезать «только в воронке»
  или «Переговоры» было нельзя, порядка «кому звонить первым» не было;
* отмеченное касание не обновляло «последнее взаимодействие» сделки;
* поиск в «Контактах» слал запрос на каждую букву, и ответ на старый запрос
  мог лечь поверх свежего;
* сводка хаба — девять COUNT подряд, 3,5–5,7 с на проде.
"""
from __future__ import annotations

import asyncio
import os
import pathlib
import re
import subprocess
import sys
import uuid

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 993_917


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


class _Pool:
    def __init__(self, rows=None, crm=None):
        self.rows = rows or []
        self.crm = crm or []
        self.calls = []

    async def fetch(self, q, *a):
        self.calls.append(("fetch", q, a))
        return self.crm if "FROM contact_crm WHERE" in q else self.rows

    async def fetchval(self, q, *a):
        self.calls.append(("fetchval", q, a))
        return len(self.rows)

    async def fetchrow(self, q, *a):
        self.calls.append(("fetchrow", q, a))
        return None

    async def execute(self, q, *a):
        self.calls.append(("execute", q, a))
        return "UPDATE 1"


def test_in_crm_slice_and_work_orders():
    from services.contacts_hub import repository as repo
    where, _, _ = repo._segment_where(7, {"in_crm": True})
    assert "contact_crm" in where, "срез «в воронке» не ограничивает список"
    where, _, _ = repo._segment_where(7, {})
    assert "contact_crm" not in where
    # Сегмент для рассылок срез «в воронке» не наследует: это вид списка CRM.
    assert "in_crm" not in repo._SEG_FILTER_KEYS


def test_list_rows_carry_the_deal():
    from services.contacts_hub import repository as repo
    a, b = uuid.uuid4(), uuid.uuid4()
    pool = _Pool(rows=[{"id": a, "first_name": "Анна"}, {"id": b, "first_name": "Борис"}],
                 crm=[{"contact_id": a, "stage": "negotiation", "deal_value": 1500.0,
                       "currency": "UAH", "next_reminder_at": None,
                       "next_reminder_text": None, "last_interaction_at": None,
                       "last_interaction_type": "call"}])
    res = asyncio.run(repo.get_contacts(pool, 7, with_crm=True, sort_by="reminder"))
    by = {c["first_name"]: c for c in res["contacts"]}
    assert by["Анна"]["crm"]["stage_label"] == "Переговоры"
    assert by["Анна"]["crm"]["last_interaction_label"] == "Звонок"
    assert by["Борис"]["crm"] is None, "человек без сделки показан как сделка"
    sql = next(q for kind, q, _ in pool.calls if kind == "fetch" and "unified_contacts" in q)
    assert "next_reminder_at" in sql and "NULLS LAST" in sql
    crm_q = [c for c in pool.calls if "FROM contact_crm WHERE" in c[1]]
    assert len(crm_q) == 1, "сделки читаются по запросу на человека"
    assert crm_q[0][2][0] == 7, "сводка сделок не ограничена владельцем"


def test_plain_list_does_not_read_deals():
    from services.contacts_hub import repository as repo
    pool = _Pool(rows=[{"id": uuid.uuid4(), "first_name": "Анна"}])
    asyncio.run(repo.get_contacts(pool, 7))
    assert not [c for c in pool.calls if "FROM contact_crm WHERE" in c[1]]


def test_touch_updates_last_interaction_without_creating_a_deal():
    from services.contacts_hub import crm_engine
    pool = _Pool()

    async def _ok(*_a, **_k):
        return 1
    pool.fetchval = _ok
    asyncio.run(crm_engine.log_crm_activity(pool, 7, str(uuid.uuid4()), "call", "созвон"))
    sqls = [q for kind, q, _ in pool.calls if kind == "execute"]
    assert any("UPDATE contact_crm" in q and "last_interaction_at" in q for q in sqls)
    assert not any("INSERT INTO contact_crm " in q for q in sqls), (
        "заметка о человеке завела ему сделку")


def test_stats_is_one_pass():
    src = _read("services/contacts_hub/repository.py")
    body = src[src.index("async def get_contact_stats"):src.index("\nasync def ", src.index("async def get_contact_stats") + 10)]
    assert body.count("FROM unified_contacts WHERE owner_id=$1") <= 2, (
        "сводка снова считает каждый счётчик отдельным проходом")
    assert "FILTER (WHERE" in body


def test_clients_endpoint_reads_stage_slice_and_order():
    src = _read("services/mini_app_broadcast.py")
    body = src[src.index("async def crm_contacts"):src.index("async def crm_contact_create")]
    for needle in ('request.query.get("stage")', 'in_crm', '"reminder"', '"touched"',
                   "with_crm=True", '"crm": c.get("crm")', "Неизвестный этап воронки"):
        assert needle in body, needle


def test_hub_list_passes_order_and_deals():
    src = _read("services/mini_app_uch.py")
    assert "with_crm=True" in src and "_CONTACT_SORTS" in src
    assert "in_crm=request.query.get('in_crm') == '1'" in src


def test_hub_search_is_debounced_and_ordered():
    js = _read("mini_app/screens/app_contacts.js")
    fn = js[js.index("function searchContacts"):js.index("\n}", js.index("function searchContacts"))]
    assert "setTimeout" in fn, "поиск снова шлёт запрос на каждую букву"
    load = js[js.index("async function loadContacts"):]
    assert "seq !== CONTACT_LOAD_SEQ" in load and "let CONTACT_LOAD_SEQ" in _read("mini_app/index.html"), (
        "устаревший ответ снова ложится поверх свежего")
    assert "crmAct('row',c.crm)" in load


def _kit():
    js = _read("mini_app/screens/crm_clients.js")
    return js[js.index("function crmAct"):]


def test_client_card_shows_the_deal_inline():
    js = _read("mini_app/screens/crm_clients.js")
    assert "openContactCRM(" not in js, "сделка снова спрятана за отдельным экраном"
    kit = _kit()
    for op in ("row", "deal", "dealBlock", "stage:", "value:", "remind", "unremind:", "touch",
               "tools", "slice", "sort", "params", "export:", "phone", "chat"):
        assert op in kit[kit.index("return {"):], op
    # Сделка грузится отдельно и не держит карточку (открытие не ждёт её ответа).
    open_fn = js[js.index("async function openCrmClient"):js.index("function renderCrmClient")]
    assert "crmAct('deal', crmClient)" in open_fn and "await crmAct" not in open_fn
    assert 'id="crmTools"' in _read("mini_app/index.html")


def test_module_adds_one_name_to_the_first_open():
    """Каждое имя функции модуля ложится в карту первого открытия, а
    верхнеуровневые const/let — в саму страницу (tests/test_miniapp_lazy.py)."""
    js = _read("mini_app/screens/crm_clients.js")
    tail = js[js.index("// ── CRM: сделка в карточке"):]
    assert len(re.findall(r"^(?:async\s+)?function\s", tail, re.M)) == 1
    assert not re.findall(r"^(?:let|const|var)\s", tail, re.M)
    assert "crmAct." not in tail, "функция как значение остаётся в странице целиком"


def test_row_html_marks_overdue_and_skips_non_clients():
    kit = _kit()
    fn = kit[kit.index("function row(crm)"):kit.index("async function deal(")]
    assert "if (!crm) return ''" in fn
    assert "просрочено" in fn


# ── Живая база: SQL срезов и порядков ─────────────────────────────────────────
@pytest.mark.parametrize("width", [320, 390])
def test_summary_open_slice_and_csv_on_production_build(width):
    from tests.browser_env import browser_missing_reason

    reason = browser_missing_reason()
    if reason:
        pytest.skip(reason)
    result = subprocess.run(
        ["node", "deploy/scripts/check_crm_client.mjs"],
        cwd=ROOT, env={**os.environ, "PYTHON": sys.executable, "CRM_FIXTURE_WIDTH": str(width)},
        capture_output=True, text=True, timeout=60, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"OK {width}px: active CSV" in result.stdout, result.stdout


_LOOP = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


@pytest.fixture(scope="module")
def pool():
    if not DSN:
        pytest.skip("нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")
    import asyncpg

    async def _mk():
        return await asyncpg.create_pool(DSN, min_size=1, max_size=2)
    try:
        p = _run(_mk())
    except Exception as exc:
        pytest.skip(f"Postgres по INFRAGRAM_TEST_DSN недоступен: {str(exc)[:120]}")
    _run(p.execute("DELETE FROM unified_contacts WHERE owner_id=$1", OWNER))
    yield p
    _run(p.execute("DELETE FROM unified_contacts WHERE owner_id=$1", OWNER))
    _run(p.close())


def test_slices_and_orders_on_postgres(pool):
    from services.contacts_hub import crm_engine
    from services.contacts_hub import repository as repo

    ids = {}
    for name in ("Иван", "Анна", "Пётр"):
        ids[name] = _run(pool.fetchval(
            "INSERT INTO unified_contacts (owner_id, telegram_user_id, first_name) "
            "VALUES ($1, $2, $3) RETURNING id",
            OWNER, 7_700_000_000 + len(ids), name))
    _run(pool.execute(
        "INSERT INTO contact_crm (owner_id, contact_id, stage, deal_value, currency, "
        "next_reminder_at) VALUES ($1,$2,'negotiation',1500,'UAH', NOW() + interval '2 days'),"
        " ($1,$3,'lead',0,'USD', NOW() - interval '1 day')",
        OWNER, ids["Анна"], ids["Пётр"]))

    res = _run(repo.get_contacts(pool, OWNER, in_crm=True, sort_by="reminder", with_crm=True))
    assert [c["first_name"] for c in res["contacts"]] == ["Пётр", "Анна"]
    assert res["total"] == 2
    assert res["contacts"][1]["crm"]["stage_label"] == "Переговоры"

    res = _run(repo.get_contacts(pool, OWNER, sort_by="touched", with_crm=True))
    assert res["total"] == 3 and {c["first_name"]: c["crm"] for c in res["contacts"]}["Иван"] is None

    _run(crm_engine.log_crm_activity(pool, OWNER, str(ids["Анна"]), "call", "созвон"))
    _run(crm_engine.log_crm_activity(pool, OWNER, str(ids["Иван"]), "note", "без сделки"))
    res = _run(repo.get_contacts(pool, OWNER, sort_by="touched", with_crm=True))
    assert res["contacts"][0]["first_name"] == "Анна"
    assert res["contacts"][0]["crm"]["last_interaction_label"] == "Звонок"
    assert not _run(pool.fetchval(
        "SELECT 1 FROM contact_crm WHERE contact_id=$1", ids["Иван"])), (
        "касание завело человеку сделку")

    stats = _run(repo.get_contact_stats(pool, OWNER))
    assert stats["total"] == 3


# ── Вторая пачка: просрочка, валюта владельца, выгрузка со сделкой ───────────

def test_open_deals_list_and_csv_share_owner_scope_on_postgres(pool, monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from services import mini_app_api, mini_app_broadcast, mini_app_uch

    owner, stranger = OWNER + 100, OWNER + 101
    monkeypatch.setattr(mini_app_api, "_get_uid",
                        lambda req: int(req.headers.get("X-Uid", "0")) or None)

    async def check():
        async def insert(uid, name, stage, tag=None):
            cid = await pool.fetchval(
                "INSERT INTO unified_contacts (owner_id,first_name,tags) "
                "VALUES ($1,$2,$3) RETURNING id", uid, name, [tag] if tag else [])
            if stage != "none":
                await pool.execute("INSERT INTO contact_crm (owner_id,contact_id,stage) "
                                   "VALUES ($1,$2,$3)", uid, cid, stage)
            return str(cid)

        try:
            lead = await insert(owner, "fixture-open-lead", "lead", "vip")
            legacy = await insert(owner, "fixture-open-legacy", "__open__")
            null_stage = await insert(owner, "fixture-open-null-stage", None)
            won = await insert(owner, "fixture-closed-won", "won")
            lost = await insert(owner, "fixture-closed-lost", "lost")
            await insert(owner, "fixture-no-deal", "none")
            await insert(stranger, "fixture-foreign", "lead")
            await pool.execute("INSERT INTO contact_crm (owner_id,contact_id,stage) "
                               "VALUES ($1,$2,'lead')", stranger, won)
            app = web.Application()
            mini_app_broadcast.setup_routes(app, pool)
            mini_app_uch.setup_routes(app, pool)
            async with TestClient(TestServer(app)) as client:
                headers = {"X-Uid": str(owner)}
                lists = "/api/miniapp/crm/contacts?"
                csvs = "/api/miniapp/uch/export/csv?"
                async def page(params):
                    r = await client.get(lists + params, headers=headers)
                    assert r.status == 200, await r.text()
                    body = await r.json()
                    return {c["id"] for c in body["contacts"]}, body["total"]

                assert await page("stage=__open__&open=1") == ({lead, legacy, null_stage}, 3)
                assert await page("stage=__open__&open=1&tag=vip") == ({lead}, 1)
                assert await page("in_crm=1") == ({lead, legacy, null_stage, won, lost}, 5)
                assert await page("stage=won") == ({won}, 1)
                assert (await client.get(lists + "stage=__open__", headers=headers)).status == 400
                for path in (lists + "stage=__open__&open=1", csvs + "crm_stage=__open__&open=1"):
                    assert (await client.get(path)).status == 401

                r = await client.get(csvs + "crm_stage=__open__&open=1", headers=headers)
                assert r.status == 200, await r.text()
                result = await r.text()
                for cid in (lead, legacy, null_stage):
                    assert cid in result
                for unwanted in ("fixture-closed", "fixture-no-deal", "fixture-foreign"):
                    assert unwanted not in result
                r = await client.get(csvs + "crm_stage=__open__", headers=headers)
                assert r.status == 200, await r.text()
                result = await r.text()
                assert legacy in result and lead not in result
                assert (await client.get(csvs + "crm_stage=__open__&open=1&tag=missing",
                                         headers=headers)).status == 400
        finally:
            await pool.execute("DELETE FROM unified_contacts WHERE owner_id=ANY($1::bigint[])",
                               [owner, stranger])

    _run(check())


def test_due_slice_matches_the_overdue_count():
    from services.contacts_hub import crm_engine
    from services.contacts_hub import repository as repo
    where, _, _ = repo._segment_where(7, {"crm_due": True})
    assert "next_reminder_at < NOW()" in where
    src = (ROOT / "services/contacts_hub/crm_engine.py").read_text(encoding="utf-8")
    body = src[src.index("async def count_crm_overdue"):src.index("async def pipeline")]
    assert "next_reminder_at < NOW()" in body, "чип и срез «Просрочено» считают по-разному"
    assert "overdue_now" in src
    assert crm_engine  # импорт модуля не падает


def test_new_deal_takes_owner_currency(monkeypatch):
    from services import owner_currency
    from services.contacts_hub import crm_engine

    async def _settings(_pool, _owner):
        return {"currency": "UAH", "manual_rates": {}}
    monkeypatch.setattr(owner_currency, "get_settings", _settings)

    class P(_Pool):
        async def fetchval(self, q, *a):
            return 1
    pool = P()
    asyncio.run(crm_engine.upsert_crm(pool, 7, str(uuid.uuid4()), {"stage": "lead"}))
    ins = [a for kind, q, a in pool.calls if kind == "execute" and "INSERT INTO contact_crm" in q]
    assert ins and ins[0][4] == "UAH", "новая сделка снова в долларах"


def test_export_carries_the_deal():
    from services.contacts_hub import export_engine as ex
    row = {"id": "1", "first_name": "Анна", "crm_stage": "won", "crm_deal_value": 900.0,
           "crm_currency": "UAH", "crm_next_reminder_at": None}
    text = ex._csv_text([row])
    head, line = text.splitlines()[:2]
    assert head.endswith("CRM Stage,Deal Value,Deal Currency,Next Reminder")
    assert "Выиграно,900.0,UAH," in line
    plain = ex._csv_text([{"id": "2", "first_name": "Борис"}]).splitlines()[1]
    assert plain.endswith(",,,,"), "человек без сделки получил сделку в выгрузке"


def test_clients_export_uses_the_same_slice():
    kit = _kit()
    fn = kit[kit.index("async function exportSlice"):]
    assert "params(new URLSearchParams(), 'crm_stage')" in fn and "/api/miniapp/uch/export/" in fn
    assert "crmAct('params', query)" in _read("mini_app/index.html"), (
        "список и выгрузка разбирают срез по-разному")
    # Выгрузка — в меню «⋯» вместе с настройками: кнопок на экране не прибавилось.
    assert "onclick=\"crmAct('more')\"" in kit
    assert "if (v === 'export') return exportSlice(origin);" in kit
    assert "openTicketLink('/api/miniapp/uch/export/csv?' + query.toString(), null, origin)" in fn


def test_card_writes_and_calls_from_the_owners_own_device():
    js = _read("mini_app/screens/crm_clients.js")
    kit = _kit()
    fn = kit[kit.index("function chat()"):kit.index("// ── Срез")]
    assert "https://t.me/" in fn and "tg.openTelegramLink" in fn
    assert "api(" not in fn, "«Написать» снова шлёт сообщение через сервер"
    assert 'href="tel:' in js


def test_funnel_summary_keeps_currencies_apart():
    kit = _kit()
    start = kit.index("function summary(")
    fn = kit[start:kit.index("\n  return {", start)]
    assert "by_currency" in fn and "money(" in fn
    assert "'lost'" in fn, "проигранные сделки считаются «в работе»"
    assert 'id="crmSummary"' in kit


# ── История в карточке, причина проигрыша, карточка после добавления ─────────

def test_card_history_shows_stage_changes_with_touches():
    from services.contacts_hub import crm_engine
    src = _read("services/contacts_hub/crm_engine.py")
    body = src[src.index("async def get_stage_history"):src.index("async def crm_summaries")]
    assert "NOT backfilled" in body, "восстановленные переходы показаны с выдуманной датой"
    assert "deal_kind = 'contact'" in body and "owner_id = $1" in body
    assert "get_stage_history" in _read("services/crm_card.py")
    kit = _kit()
    assert "deal.history" in kit and "'Этап: '" in kit
    assert crm_engine.STAGE_LABELS["lost"] == "Проиграно"


def test_history_rows_are_labelled():
    from services.contacts_hub import crm_engine

    class P:
        async def fetch(self, q, *a):
            assert a[0] == 7 and a[1] == "abc"
            return [{"from_stage": "lead", "to_stage": "won", "deal_value": 0,
                     "currency": "UAH", "changed_at": None}]
    rows = asyncio.run(crm_engine.get_stage_history(P(), 7, "abc"))
    assert rows == [{"from_label": "Лид", "to_label": "Выиграно", "changed_at": None}]


def test_lost_asks_why():
    kit = _kit()
    fn = kit[kit.index("async function lost("):kit.index("function quick(")]
    assert "askChoice" in fn and "'Проиграно: ' + reason" in fn
    assert "k === 'lost' ? lost(btn)" in kit


def test_new_client_opens_its_card():
    js = _read("mini_app/screens/app_content_graph.js")
    fn = js[js.index("async function submitCrmContactCreate"):]
    fn = fn[:fn.index("\n}")]
    assert "openCrmClient(" in fn, "после добавления клиента его снова надо искать в списке"


# ── Остывание и прогноз ──────────────────────────────────────────────────────

def test_cold_slice_and_counter_share_one_condition():
    from services.contacts_hub import crm_engine
    from services.contacts_hub import repository as repo
    where, _, _ = repo._segment_where(7, {"crm_cold": True})
    assert crm_engine.COLD_SQL in where, "чип и срез «Остывают» считают по-разному"
    assert "next_reminder_at IS NULL" in crm_engine.COLD_SQL, "клиент с будущим напоминанием не остывает"
    assert "'lost'" not in crm_engine.COLD_SQL and "'won'" not in crm_engine.COLD_SQL
    assert "'cold_now'" in _read("services/contacts_hub/crm_engine.py")
    assert "crm_cold=request.query.get('cold') == '1'" in _read("services/mini_app_uch.py")


def test_summary_shows_forecast_from_history():
    kit = _kit()
    fn = kit[kit.index("async function forecast()"):kit.index("function summary(")]
    assert "/api/miniapp/crm/funnel_analytics" in fn and "forecast_by_currency" in fn
    assert "query.set('cold', '1')" in kit


def test_history_rewinds_the_deal():
    """Перемотка сделки: путь в днях, самая долгая пауза и паузы в ленте — по датам, без ИИ."""
    kit = open(os.path.join(ROOT, "mini_app", "screens", "crm_clients.js"), encoding="utf-8").read()
    assert "Самый длинный интервал" in kit and "crm-pause" in kit
    assert "По показанным событиям" in kit and "Недостаточно дат" in kit
    assert "acts.slice(0, 10)" in kit  # в ленте по-прежнему десять последних
    css = open(os.path.join(ROOT, "mini_app", "crm_look.css"), encoding="utf-8").read()
    assert ".crm-pause-top" in css
