"""Проверки прокси пишутся в ОДИН журнал, и список говорит об устойчивости.

РАЗРЫВ ПЕРВЫЙ — второй источник правды. Сторож прокси писал о каждой
проверке ДВЕ записи подряд: в `proxy_health_log` и в `proxy_quality_log`.
Читал только второй — его берут экран истории прокси (🕘), советчик
инфраструктуры и детектор аномалий, и его же чистит `db_maintenance`.
`proxy_health_log` не читал НИКТО. При этом выглядел он лучше: колонок
больше (`owner_id`, `dc_id`, `error`), то есть агент, подключающий историю к
экрану, выбрал бы по подписи именно его. А `dc_id` и `error` в него не
писались ни разу, и писало его одно единственное место. Ровно тот случай из
CLAUDE.md: мёртвый дубль опасен не строками, а тем, что ЖДЁТ вызова.

РАЗРЫВ ВТОРОЙ — в списке прокси видно только нынешнее «жив/мёртв». Прокси,
отваливающийся каждый день на час, выглядел там ровно как надёжный, и узнать
разницу можно было, лишь ткнув в каждый по очереди. А простой прокси — это
простаивающие аккаунты, целые сами по себе. Сводка за неделю считается по
ПОКАЗАННОЙ странице из того же единственного журнала.
"""
from __future__ import annotations

import ast
import os
import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]

import sys  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from miniapp_source import api_function, miniapp_source  # noqa: E402

HTML = miniapp_source()
BOT = (ROOT / "bot" / "handlers" / "proxy_manager.py").read_text(encoding="utf-8")


def _code(text: str) -> str:
    """Текст без комментариев: в них дубль ЦИТИРУЕТСЯ по имени."""
    return "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))


def test_nobody_writes_the_second_journal():
    bad = []
    for path in sorted(ROOT.glob("**/*.py")):
        if "__pycache__" in str(path) or path.name == pathlib.Path(__file__).name:
            continue
        src = _code(path.read_text(encoding="utf-8", errors="replace"))
        if re.search(r"INSERT\s+INTO\s+proxy_health_log", src, re.I):
            bad.append(str(path.relative_to(ROOT)))
    assert not bad, (
        "вторая запись о той же проверке прокси вернулась — журнал проверок "
        "один, `proxy_quality_log`:\n  " + "\n  ".join(bad))


def test_the_surviving_journal_is_the_one_that_is_read():
    """Пробник: если бы читали health_log, правило выше было бы вредным."""
    readers = []
    for name in ("services/mini_app_proxies.py", "services/infra_advisor.py",
                 "services/anomaly_detector.py"):
        src = (ROOT / name).read_text(encoding="utf-8")
        if re.search(r"(?:FROM|JOIN)\s+proxy_quality_log", src, re.I):
            readers.append(name)
    assert len(readers) >= 3, (
        f"читателей единственного журнала найдено {len(readers)} — "
        "измеритель смотрит не туда либо журнал сменили")


def test_the_list_counts_stability_from_that_same_journal():
    body = api_function("proxies")
    assert body, "хендлер списка прокси не найден"
    code = _code(body)
    assert "proxy_quality_log" in code, (
        "сводка устойчивости читает не тот журнал, что экран истории — "
        "два источника правды об одном и том же")
    assert "proxy_health_log" not in code, "вернулся мёртвый дубль"
    # Скоуп держит присоединение: своего owner_id у журнала нет.
    assert "JOIN user_proxies" in code and "up.owner_id = $1" in code, (
        "сводка считает проверки чужих прокси: у журнала нет owner_id, и "
        "скоуп может держать только присоединение")
    # По показанной странице, а не по всему пулу.
    assert 'r["id"] for r in rows' in code, (
        "сводка считается по всему пулу ради цифры, которой не видно")


def test_an_unchecked_proxy_stays_silent():
    """Ноль проверок — это «не знаю», а не «всё хорошо»."""
    code = _code(api_function("proxies"))
    assert "if not checks:" in code and "continue" in code, (
        "прокси без проверок получит uptime, посчитанный из ничего")
    assert "except Exception" in code, (
        "сбой запроса истории уронит весь список прокси")


def test_the_row_shows_it_in_russian():
    i = HTML.index("const stNote")
    row = HTML[i:i + 700]
    assert "p.stability" in HTML, "строка списка не читает сводку"
    assert "на связи" in row, "процент без слов: «99%» чего именно"
    assert "plural(st.fails" in row, (
        "число срывов без склонения — «3 срыв»")
    for word in ("uptime>=99", "uptime>=90"):
        assert word in row, (
            "цвет не отличает надёжный прокси от падающего — тогда сводка "
            "только занимает строку")


def test_the_row_says_nothing_without_history():
    i = HTML.index("const stNote")
    assert "!st ? ''" in HTML[i:i + 120], (
        "без истории строка покажет пустую сводку вместо молчания")


# ── Живая база ───────────────────────────────────────────────────────────────

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
live = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")


@live
def test_the_stability_query_runs_and_counts_only_my_proxies():
    """Текст запроса не проверяет, что база его примет (CLAUDE.md)."""
    import asyncio

    import asyncpg

    code = _code(api_function("proxies"))
    sql = next(m for m in re.findall(r'"""(SELECT q\.proxy_id.*?)"""', code, re.S))

    async def run():
        conn = await asyncpg.connect(DSN)
        try:
            mine, theirs = 990401, 990402
            await conn.execute(
                "DELETE FROM proxy_quality_log WHERE proxy_id IN "
                "(SELECT id FROM user_proxies WHERE owner_id = ANY($1::bigint[]))",
                [mine, theirs])
            await conn.execute(
                "DELETE FROM user_proxies WHERE owner_id = ANY($1::bigint[])",
                [mine, theirs])
            a = await conn.fetchval(
                "INSERT INTO user_proxies(owner_id, proxy_url, proxy_type) "
                "VALUES($1,'enc-a','socks5') RETURNING id", mine)
            b = await conn.fetchval(
                "INSERT INTO user_proxies(owner_id, proxy_url, proxy_type) "
                "VALUES($1,'enc-b','socks5') RETURNING id", theirs)
            # Свой: 8 проверок, 2 неудачных. Чужой: одна неудачная.
            await conn.execute(
                "INSERT INTO proxy_quality_log(proxy_id, latency_ms, success, checked_at) "
                "SELECT $1, 100 + g, (g > 2), NOW() - (g || ' hours')::interval "
                "FROM generate_series(1,8) g", a)
            await conn.execute(
                "INSERT INTO proxy_quality_log(proxy_id, latency_ms, success) "
                "VALUES($1, 999, FALSE)", b)
            rows = await conn.fetch(sql, mine, [a, b])
            await conn.execute(
                "DELETE FROM proxy_quality_log WHERE proxy_id = ANY($1::bigint[])", [a, b])
            await conn.execute(
                "DELETE FROM user_proxies WHERE owner_id = ANY($1::bigint[])",
                [mine, theirs])
            return a, [dict(r) for r in rows]
        finally:
            await conn.close()

    mine_id, rows = asyncio.run(run())
    assert len(rows) == 1, (
        f"запрос вернул {len(rows)} строк: чужой прокси попал в сводку, "
        "хотя его id передали в списке — присоединение не держит скоуп")
    row = rows[0]
    assert row["proxy_id"] == mine_id
    assert int(row["checks"]) == 8
    assert int(row["fails"]) == 2
    assert int(row["worst_ms"]) == 108
