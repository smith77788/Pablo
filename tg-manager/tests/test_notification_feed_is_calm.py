"""Лента уведомлений читается спокойно: одна строка на событие, без шума.

Жалоба владельца (26.12.2026, скриншот ленты): «слишком неудобно и режет
глаза». На экране было:
- у каждой строки значок категории, точка и ВТОРОЙ значок в заголовке;
- одна операция — две строки: «Операция #2767 принята исполнителем · Ядро
  сообщества» и следом «Операция #2767 завершена частично за 4.6c · …»;
- один и тот же совет «10 клиентов ждут ответа» строкой каждые шесть часов;
- внутренние слова очереди («принята исполнителем») вместо человеческих.

Проверяется: сервер называет событие и его исход по-русски и даёт ключ группы,
экран сводит строки группы в одну с историей под ней, а прочтение группы
отмечает прочитанными все её записи. Ограничения и лиды не сводятся никогда:
за похожим текстом там разные аккаунты и люди.
"""
from __future__ import annotations

import asyncio
import json
import os
import pathlib
import shutil
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
VIEW = ROOT / "mini_app" / "queue_notifications_view.js"
DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 990871


def test_an_operation_is_named_by_what_it_does_and_how_it_ended():
    from services.mini_app_notifications import describe

    accepted = describe("⚙️ Операция #2767 принята исполнителем · Ядро сообщества", "notify_ops", None)
    partial = describe("⚠️ Операция #2767 завершена частично за 4.6c · Ядро сообщества", "notify_ops", None)
    assert accepted["headline"] == partial["headline"] == "Ядро сообщества"
    assert accepted["group"] == partial["group"] == "op:2767", "две строки одной операции — одна группа"
    assert accepted["status"] == {"label": "Принята в работу", "tone": "info"}
    assert partial["status"] == {"label": "Выполнена частично за 5 с", "tone": "warn"}
    assert partial["ref"] == "№2767"
    done = describe("✅ Операция #2710 завершена за 426.0c · Ферма: отлёжка", "notify_ops", None)
    assert done["status"] == {"label": "Готово за 7 мин", "tone": "ok"}
    failed = describe("❌ Операция #9 завершилась с ошибкой · Рассылка", "notify_ops", None)
    assert failed["status"]["tone"] == "bad" and failed["status"]["label"] == "Ошибка"
    quick = describe("✅ Операция #5 завершена за 0.5c · Публикация", "notify_ops", None)
    assert quick["status"]["label"] == "Готово", "«за меньше секунды» — шум, длительность не пишем"
    bare = describe("Операция #412 завершена", "notify_ops", None)
    assert bare["headline"] == "Операция №412" and bare["ref"] == "", "номер не повторяется дважды"


def test_a_repeating_digest_is_one_group_and_alerts_are_never_merged():
    from services.mini_app_notifications import describe

    a = describe("🫀 11 клиентов ждут ответа", "notify_advice", None)
    b = describe("🫀 10 клиентов ждут ответа", "notify_advice", None)
    assert a["headline"] == "11 клиентов ждут ответа", "значок в заголовке — второй значок строки"
    assert a["group"] and a["group"] == b["group"]
    farm = describe("🌾 Ферма отлёжки — сводка", "notify_ops", None)
    assert farm["group"] and farm["headline"] == "Ферма отлёжки — сводка"
    for kind, title in (("notify_error", "⚠️ Аккаунт +7 900 ограничен"),
                        ("notify_leads", "🎯 Намерение: 🤖 Infragram - Telegram OS."),
                        ("notify_newuser", "👤 Новый подписчик 42")):
        got = describe(title, kind, None)
        assert got["group"] == "", f"{kind} сводить нельзя: разные люди и аккаунты"
    assert describe("🎯 Намерение: 🤖 Infragram", "notify_leads", None)["headline"] == "Намерение: Infragram"


def test_a_linked_operation_row_joins_its_group_by_the_door():
    from services.mini_app_notifications import describe

    got = describe("📢 Рассылка завершена частично: доставлено 3", "notify_ops",
                   {"fn": "openOpDetail", "arg": 77})
    assert got["group"] == "op:77" and got["ref"] == "№77"


@pytest.mark.skipif(not shutil.which("node"), reason="нужен node")
def test_the_screen_shows_one_row_per_event_with_one_icon():
    """Строки скриншота владельца → экран: пять событий, а не девять строк."""
    rows = [
        {"id": 9, "created_at": "2026-12-26T00:10:00Z", "unread": True, "icon": "💡", "kind": "Советы",
         "kind_key": "notify_advice", "headline": "11 клиентов ждут ответа",
         "title": "🫀 11 клиентов ждут ответа", "group": "rep:a"},
        {"id": 8, "created_at": "2026-12-25T22:00:00Z", "unread": True, "icon": "⚙️", "kind": "Операции",
         "kind_key": "notify_ops", "headline": "Ядро сообщества", "ref": "№2767", "group": "op:2767",
         "status": {"label": "Выполнена частично за 5 с", "tone": "warn"},
         "link": {"fn": "openOpDetail", "arg": 2767}},
        {"id": 7, "created_at": "2026-12-25T21:59:00Z", "unread": True, "icon": "⚙️", "kind": "Операции",
         "kind_key": "notify_ops", "headline": "Ядро сообщества", "ref": "№2767", "group": "op:2767",
         "status": {"label": "Принята в работу", "tone": "info"}},
        {"id": 6, "created_at": "2026-12-25T19:00:00Z", "unread": True, "icon": "💡", "kind": "Советы",
         "kind_key": "notify_advice", "headline": "10 клиентов ждут ответа", "group": "rep:a"},
        {"id": 5, "created_at": "2026-12-25T13:00:00Z", "unread": False, "icon": "💡", "kind": "Советы",
         "kind_key": "notify_advice", "headline": "10 клиентов ждут ответа", "group": "rep:a"},
        {"id": 4, "created_at": "2026-12-25T12:00:00Z", "unread": False, "icon": "🎯", "kind": "Лиды и заявки",
         "kind_key": "notify_leads", "headline": "Намерение: Infragram", "group": ""},
        {"id": 3, "created_at": "2026-12-25T11:00:00Z", "unread": False, "icon": "⚠️", "kind": "Ограничения",
         "kind_key": "notify_error", "headline": "Аккаунт ограничен"},
        {"id": 2, "created_at": "2026-12-25T10:00:00Z", "unread": False, "icon": "⚠️", "kind": "Ограничения",
         "kind_key": "notify_error", "headline": "Аккаунт ограничен"},
        {"id": 1, "created_at": "2026-12-25T09:00:00Z", "unread": False, "icon": "x", "kind": "Т",
         "headline": "<b>не разметка</b>", "kind_key": "bad key\" onclick=\"x"},
    ]
    kinds = [{"key": "notify_ops", "label": "Операции", "count": 2, "unread": 2},
             {"key": "notify_position", "label": "Позиции", "count": 0, "unread": 0},
             {"key": "notify_advice", "label": "Советы", "count": 3, "unread": 2}]
    src = VIEW.read_text(encoding="utf-8").replace("export function ", "function ") + r"""
const html = {}, listeners = {}, reads = [];
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const summaries = [];
global.window = {openOpDetail: () => {}};
global.document = {
  activeElement: null,
  getElementById: id => id === 'compactQueueStyles' ? {} : null,
  querySelectorAll: sel => sel === '#nfList details'
    ? [...html.nfList.matchAll(/<details id="(nf-\d+)"/g)].map(m => ({
        id: m[1], isConnected: true, open: false,
        querySelector: q => q === 'summary' ? {addEventListener: (_, f) => summaries.push([m[1], f])} : null}))
    : [],
};
renderQueueNotifications({
  unread: 4, kinds: KINDS, pref: '', unreadOnly: false, rows: ROWS, hasMore: false, expanded: new Set(),
  txt: (id, v) => { html[id] = v; }, esc, empty: () => '', num: String, ago: () => 'недавно',
  dayLabel: iso => iso.slice(0, 10), read: ids => reads.push(ids), current: () => true,
});
for (const [id, f] of summaries) if (id === 'nf-8' || id === 'nf-9' || id === 'nf-4') f();
console.log(JSON.stringify({
  rows: [...html.nfList.matchAll(/<details id="nf-(\d+)"/g)].map(m => Number(m[1])),
  list: html.nfList, chips: html.nfChips, reads,
}));
""".replace("ROWS", json.dumps(rows, ensure_ascii=False), 1).replace("KINDS", json.dumps(kinds, ensure_ascii=False), 1)
    out = json.loads(subprocess.check_output(["node", "-e", src], text=True, timeout=10))
    assert out["rows"] == [9, 8, 4, 3, 2, 1], "операция и повторы свернулись, ограничения остались каждое"
    row8 = out["list"].split('id="nf-8"', 1)[1].split("</details>", 1)[0]
    assert "Выполнена частично за 5 с" in row8 and "№2767" in row8
    assert "Принята в работу" in row8, "ранний шаг операции виден в истории под строкой"
    assert "Открыть операцию" in row8
    row9 = out["list"].split('id="nf-9"', 1)[1].split("</details>", 1)[0]
    assert "ещё 2 раза" in row9
    assert row9.count("💡") == 1 and "●" not in out["list"], "один значок на строку, без точки-символа"
    assert "&lt;b&gt;" in out["list"] and 'onclick="x' not in out["list"], "текст и ключи экранированы"
    assert sorted(out["reads"]) == [["8", "7"], ["9", "6"]], "прочтение строки читает все её непрочитанные записи"
    assert "Позиции" not in out["chips"], "пустая категория — не чип"
    assert 'data-nf-kind="notify_advice"' in out["chips"] and "Новые<small>4</small>" in out["chips"]


@pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")
def test_the_feed_answers_with_groups_and_category_counts():
    from database import db

    async def go():
        import asyncpg
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer

        from services import mini_app_api as M
        from services import mini_app_notifications as NF

        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        orig = M._get_uid
        M._get_uid = lambda r: OWNER
        await pool.execute("DELETE FROM notification_feed WHERE owner_id=$1", OWNER)
        try:
            await db._feed_record(pool, OWNER, "op_started",
                                  "⚙️ <b>Операция #2767</b> принята исполнителем · Ядро сообщества", "start:2767")
            await db._feed_record(pool, OWNER, "op_complete",
                                  "⚠️ <b>Операция #2767</b> завершена частично за 4.6c · Ядро сообщества\nИтог",
                                  "done:2767")
            await db._feed_record(pool, OWNER, "advice", "🫀 <b>10 клиентов ждут ответа</b>\nОтветьте", None)
            app = web.Application()
            NF.setup_routes(app, pool)
            client = TestClient(TestServer(app))
            await client.start_server()
            try:
                d = await (await client.get("/api/miniapp/notifications")).json()
                await client.post("/api/miniapp/notifications/read",
                                  json={"ids": [i["id_text"] for i in d["items"] if i["group"] == "op:2767"]})
                after = await (await client.get("/api/miniapp/notifications")).json()
            finally:
                await client.close()
        finally:
            M._get_uid = orig
            await pool.execute("DELETE FROM notification_feed WHERE owner_id=$1", OWNER)
            await pool.close()
        return d, after

    loop = asyncio.new_event_loop()
    try:
        d, after = loop.run_until_complete(go())
    finally:
        loop.close()
    ops = [i for i in d["items"] if i["group"] == "op:2767"]
    assert len(ops) == 2 and {i["headline"] for i in ops} == {"Ядро сообщества"}
    assert ops[0]["title"].startswith("⚠️ Операция #2767"), "title не тронут: его читают другие"
    kinds = {k["key"]: k for k in d["kinds"]}
    assert kinds["notify_ops"]["count"] == 2 and kinds["notify_ops"]["unread"] == 2
    assert kinds["notify_advice"]["count"] == 1 and kinds["notify_leads"]["count"] == 0
    assert all(i["kind_key"] in kinds for i in d["items"])
    assert after["unread"] == 1, "обе записи операции прочитаны одним запросом"
