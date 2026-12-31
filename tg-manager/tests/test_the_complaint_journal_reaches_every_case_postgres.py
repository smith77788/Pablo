"""Журнал обращений доходит до каждого дела и считает срез, а не всё подряд.

Экран «Жалобы» показывал первую страницу в тридцать записей и писал под ней
«Показаны 30 из 212 — остальные не поместились»: тридцать первое дело нельзя
было открыть ничем. Хуже того, число 212 было общим счётом всех дел владельца
и стояло рядом с результатом поиска: «Показаны 3 из 212» — число не о том, что
на экране.

Нужен живой Postgres: проверяются страницы одного и того же SQL и счёт под
фильтром, а заглушка пула SQL не исполняет.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 993477

_LOOP: "asyncio.AbstractEventLoop | None" = None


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
        return await asyncpg.create_pool(DSN, min_size=1, max_size=4)

    try:
        p = _run(_mk())
    except Exception as exc:
        pytest.skip(f"Postgres по INFRAGRAM_TEST_DSN недоступен: {str(exc)[:120]}")
    _run(_clean(p))
    _run(p.execute(
        "INSERT INTO platform_users(user_id, username) VALUES($1,'abuse_page_test') "
        "ON CONFLICT (user_id) DO NOTHING", OWNER))
    _run(_seed(p))
    yield p
    _run(_clean(p))
    _run(p.close())


async def _clean(p) -> None:
    await p.execute("DELETE FROM abuse_reports WHERE owner_id=$1", OWNER)
    await p.execute("DELETE FROM platform_users WHERE user_id=$1", OWNER)


async def _seed(p) -> None:
    """70 дел: 40 отправленных по @alpha и 30 неудачных по @beta."""
    for i in range(70):
        sent = i < 40
        await p.execute(
            """INSERT INTO abuse_reports(owner_id, ref_id, target, category, status,
                                         recipient, channel, created_at)
               VALUES($1,$2,$3,'spam',$4,'mail@example.org','email', now() - ($5 || ' minutes')::interval)""",
            OWNER, f"R-{i:03d}", "@alpha" if sent else "@beta",
            "sent" if sent else "send_failed", str(i))


def test_the_second_page_is_not_the_first_one_again(pool):
    from services import abuse_report

    first = _run(abuse_report.history(pool, OWNER, limit=30))
    second = _run(abuse_report.history(pool, OWNER, limit=30, offset=30))
    third = _run(abuse_report.history(pool, OWNER, limit=30, offset=60))
    assert len(first) == 30 and len(second) == 30 and len(third) == 10
    refs = [r["ref_id"] for r in first + second + third]
    assert len(set(refs)) == 70, "страницы пересеклись или потеряли дела"


def test_the_pages_together_hold_every_case(pool):
    from services import abuse_report

    seen: set[str] = set()
    off = 0
    while True:
        page = _run(abuse_report.history(pool, OWNER, limit=25, offset=off))
        if not page:
            break
        seen.update(r["ref_id"] for r in page)
        off += len(page)
        assert off <= 200, "обход не кончается — страница не двигает offset"
    assert len(seen) == 70


def test_the_total_counts_the_slice_not_the_whole_journal(pool):
    from services import abuse_report

    assert _run(abuse_report.history_total(pool, OWNER)) == 70
    assert _run(abuse_report.history_total(pool, OWNER, q="beta")) == 30
    assert _run(abuse_report.history_total(pool, OWNER, status="send_failed")) == 30
    # «submitted» в продукте значит и старое «sent» — счёт обязан это помнить.
    assert _run(abuse_report.history_total(pool, OWNER, status="submitted")) == 40


def test_the_slice_total_matches_what_the_slice_returns(pool):
    from services import abuse_report

    rows = _run(abuse_report.history(pool, OWNER, limit=100, q="beta"))
    assert len(rows) == _run(abuse_report.history_total(pool, OWNER, q="beta"))


def test_a_journal_row_keeps_every_field_it_has(pool):
    """asyncpg отдаёт keys() одноразовым итератором.

    Код спрашивал у него «есть такое поле?» по одному разу на каждое поле
    строки — и после первого вопроса итератор был пуст. Владелец видел журнал
    без номеров дел, без целей, без дат: всё, что лежало в базе, терялось по
    дороге на экран.
    """
    from services import abuse_report

    rows = _run(abuse_report.history(pool, OWNER, limit=3))
    assert rows, "журнал пуст — дела не засеялись"
    first = rows[0]
    assert first["ref_id"], "номер дела потерялся"
    assert first["target"].startswith("@"), "цель жалобы потерялась"
    assert first["category"] == "spam", "категория потерялась"
    assert first["recipient"], "получатель потерялся"
    assert first["created_at"], "дата потерялась"
