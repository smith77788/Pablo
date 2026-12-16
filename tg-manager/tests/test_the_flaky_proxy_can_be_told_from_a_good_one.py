"""Прокси, который падает каждый день, выглядел как надёжный.

РАЗРЫВ. Проверки прокси копятся с самого начала: `proxy_quality_log` пишут и
проверка из бота (`bot/handlers/proxy_manager.py`), и фоновые циклы, а
`services/db_maintenance.py` хранит записи 30 дней. Читали журнал только
внутренние советчики (`infra_advisor`, `anomaly_detector`, `recovery_engine`),
а у ВЛАДЕЛЬЦА двери к нему не было ни одной: экран «Прокси» показывает
нынешнее «🟢 Работает / 🔴 Не отвечает», и прокси, отваливающийся каждый день
на час, в списке неотличим от надёжного. Решение «этот пора менять»
принимать было нечем.

Ловушки этого места, за каждую из которых здесь стоит проверка:

  • в `proxy_quality_log` НЕТ `owner_id` — скоуп берётся присоединением к
    `user_proxies` внутри запроса, а не проверкой в обработчике;
  • «чужой прокси» и «свой, но ещё не проверенный» — разные ответы: 404
    против пустой истории, иначе владелец ищет несуществующую поломку;
  • свод («падал N раз из M») считает ВСЯ таблица, а не показанная страница;
  • задержка — медиана, а не среднее: одна проверка на девять секунд среднее
    портит, а медиану нет;
  • текст ошибки сети владельцу читать нечем — он проходит через `_owner_ru`.
"""
from __future__ import annotations

import asyncio
import os
import re

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROXIES = open(os.path.join(ROOT, "services", "mini_app_proxies.py"),
               encoding="utf-8").read()
SCREEN = open(os.path.join(ROOT, "mini_app", "screens", "proxy_history.js"),
              encoding="utf-8").read()

import sys  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from miniapp_source import miniapp_source  # noqa: E402

HTML = miniapp_source()
DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
live = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")


def _handler() -> str:
    i = PROXIES.index("async def proxy_history(")
    return PROXIES[i:PROXIES.index("\n    async def ", i + 10)]


# ── Дверь существует и доступна с экрана ───────────────────────────────────

def test_the_route_is_registered_and_the_row_has_a_button():
    assert ('app.router.add_get("/api/miniapp/proxy/{proxy_id}/history", '
            "proxy_history)") in PROXIES, "маршрут не зарегистрирован"
    assert 'onclick="pxHistory(${Number(p.id)}' in HTML, (
        "кнопки истории нет в строке прокси — непонятно, чья история")
    assert '<script src="screens/proxy_history.js"></script>' in HTML, (
        "скрипт экрана не подключён — onclick упадёт на ReferenceError")


def test_the_label_in_the_handler_is_escaped_for_a_js_literal():
    """Метку пишет владелец, и она попадает внутрь атрибута onclick."""
    m = re.search(r'onclick="pxHistory\(\$\{Number\(p\.id\)\}, \x27\$\{escJs\(', HTML)
    assert m, "метка прокси уходит в JS-литерал без escJs"


# ── Скоуп владельца и две разные пустоты ───────────────────────────────────

def test_the_owner_scope_lives_in_the_query():
    body = _handler()
    assert body.count("JOIN user_proxies up ON up.id = q.proxy_id "
                      "AND up.owner_id = $2") == 2, (
        "скоуп владельца не в запросе: у proxy_quality_log нет owner_id, и "
        "без присоединения ручка отдала бы чужую историю")


def test_a_foreign_proxy_is_not_the_same_as_an_unchecked_one():
    body = _handler()
    assert 'FROM user_proxies WHERE id=$1 AND owner_id=$2' in body
    assert '_err("Прокси не найден", 404)' in body, (
        "чужой прокси отдаёт пустую историю вместо 404")


def test_the_summary_counts_the_whole_table_and_uses_a_median():
    body = _handler()
    assert "PERCENTILE_DISC(0.5)" in body, (
        "задержка считается средним: одна проверка на девять секунд испортит "
        "число, по которому принимают решение")
    assert "COUNT(*) FILTER (WHERE NOT q.success)" in body, "провалы не считаются"
    assert "LIMIT" not in body.split("AS median_ms")[1].split("WHERE q.proxy_id")[0], (
        "свод считается по показанной странице")


def test_the_page_has_an_offset_and_a_total_order():
    body = _handler()
    assert "LIMIT $3 OFFSET $4" in body, "история не листается смещением"
    assert "ORDER BY q.checked_at DESC, q.id DESC" in body, (
        "нет однозначного довеска — страницы начнут повторять и терять проверки")
    assert "_page_meta(offset," in body


def test_the_network_error_is_translated():
    body = _handler()
    assert '_owner_ru(r["error_msg"] or "")' in body, (
        "текст ошибки сети уходит владельцу как есть — он читает по-русски")


# ── Экран ──────────────────────────────────────────────────────────────────

def test_the_screen_pages_and_does_not_invent_a_total():
    assert "offset=' + offset" in SCREEN or "offset=' + view.offset" in SCREEN, (
        "догрузка идёт без смещения")
    assert "PXH_ROWS.push" in SCREEN, "страница не доклеивается"
    assert "sum.total != null ? Number(sum.total) : rows.length" in SCREEN, (
        "экран выдумывает итог, когда сервер его не посчитал")


def test_the_empty_state_says_how_to_fill_it():
    assert "ещё ни разу не проверялся" in SCREEN
    assert "pxhCheckNow()" in SCREEN, (
        "из пустой истории проверку не запустить — владелец читает «данных "
        "нет» и не знает, что делать")


def test_a_flaky_proxy_is_called_out():
    assert "share >= 20" in SCREEN, (
        "экран печатает числа, но не говорит, что прокси пора менять")


def test_checking_refreshes_the_list_behind_the_modal():
    assert "loadProxies()" in SCREEN, (
        "после проверки список за окном остался бы со старым «жив/мёртв»")


# ── Живая база ─────────────────────────────────────────────────────────────

@live
def test_postgres_separates_the_flaky_proxy_from_the_good_one():
    import asyncpg

    uid = 991791
    hist = """SELECT q.checked_at, q.success, q.latency_ms, q.error_msg
                 FROM proxy_quality_log q
                 JOIN user_proxies up ON up.id = q.proxy_id AND up.owner_id = $2
                WHERE q.proxy_id = $1
                ORDER BY q.checked_at DESC, q.id DESC
                LIMIT $3 OFFSET $4"""
    stat = """SELECT COUNT(*) AS checks,
                      COUNT(*) FILTER (WHERE NOT q.success) AS fails,
                      PERCENTILE_DISC(0.5) WITHIN GROUP (ORDER BY q.latency_ms)
                        FILTER (WHERE q.success AND q.latency_ms IS NOT NULL)
                        AS median_ms
                 FROM proxy_quality_log q
                 JOIN user_proxies up ON up.id = q.proxy_id AND up.owner_id = $2
                WHERE q.proxy_id = $1"""

    async def run():
        conn = await asyncpg.connect(DSN)
        try:
            good = await conn.fetchval(
                "INSERT INTO user_proxies(owner_id, proxy_url) VALUES($1,$2) "
                "RETURNING id", uid, "socks5://1.1.1.1:1080")
            flaky = await conn.fetchval(
                "INSERT INTO user_proxies(owner_id, proxy_url) VALUES($1,$2) "
                "RETURNING id", uid, "socks5://2.2.2.2:1080")
            for n in range(10):
                await conn.execute(
                    "INSERT INTO proxy_quality_log(proxy_id, latency_ms, success,"
                    " error_msg, checked_at) VALUES($1,$2,true,NULL,"
                    " NOW() - make_interval(secs => $3))", good, 100 + n, n * 60)
                ok = n % 2 == 0
                await conn.execute(
                    "INSERT INTO proxy_quality_log(proxy_id, latency_ms, success,"
                    " error_msg, checked_at) VALUES($1,$2,$3,$4,"
                    " NOW() - make_interval(secs => $5))",
                    flaky, 9000 if ok else None, ok,
                    None if ok else "Connection reset by peer", n * 60)
            rows = await conn.fetch(hist, flaky, uid, 60, 0)
            sg = await conn.fetchrow(stat, good, uid)
            sf = await conn.fetchrow(stat, flaky, uid)
            # Чужой владелец не видит ни строки.
            alien = await conn.fetch(hist, flaky, uid + 1, 60, 0)
            return [dict(r) for r in rows], dict(sg), dict(sf), len(alien)
        finally:
            await conn.execute(
                "DELETE FROM proxy_quality_log WHERE proxy_id IN "
                "(SELECT id FROM user_proxies WHERE owner_id=$1)", uid)
            await conn.execute("DELETE FROM user_proxies WHERE owner_id=$1", uid)
            await conn.close()

    rows, sg, sf, alien = asyncio.run(run())
    assert alien == 0, "история прокси уходит чужому владельцу"
    assert sg["checks"] == 10 and sg["fails"] == 0, sg
    assert sf["checks"] == 10 and sf["fails"] == 5, sf
    # Медиана считается только по УДАЧНЫМ проверкам: у падающего прокси
    # удачные медленные, и это именно то, что владелец должен увидеть.
    assert sg["median_ms"] == 104 and sf["median_ms"] == 9000, (sg, sf)
    assert len(rows) == 10
    bad = [r for r in rows if not r["success"]]
    assert bad and bad[0]["error_msg"], "причина провала не сохраняется"
