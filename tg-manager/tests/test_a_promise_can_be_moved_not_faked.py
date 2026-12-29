"""Срок обещания можно перенести, а не закрывать ложным «сделано».

В приложении были только «Сделано» и «Снять». Сорванный на день срок владелец
закрывал как выполненный или снимал обещание вовсе — и то и другое врёт о
том, что он обещал клиенту (docs/INTENT.md, пункты 8, 9).
"""
from pathlib import Path

from services.crm_promises import MAX_DEFER_DAYS
from tests.miniapp_source import api_function, api_routes

ROOT = Path(__file__).resolve().parents[1]
SCREEN = (ROOT / "mini_app" / "screens" / "promises.js").read_text(encoding="utf-8")
SRC = (ROOT / "services" / "crm_promises.py").read_text(encoding="utf-8")


def _js(name: str) -> str:
    i = SCREEN.index("function " + name + "(")
    return SCREEN[i:SCREEN.index("\n}", i)]


def test_дверь_есть_и_она_пишущая():
    assert "/api/miniapp/promises/{promise_id}/defer" in api_routes()


def test_переносится_только_незакрытое_и_статус_не_трогается():
    i = SRC.index("async def defer(")
    body = SRC[i:SRC.index("\n\n\n", i)]
    assert "status IN ('open', 'check')" in body, \
        "новый срок у снятого обещания читался бы как воскрешение"
    assert "SET due_at = $3" in body and "status =" not in body.split("WHERE")[0], \
        "обещание осталось обещанием: меняется срок, а не состояние"
    assert "owner_id = $2" in body


def test_ручка_не_принимает_прошлое_и_слишком_далёкое():
    src = api_function("promise_defer")
    assert "Этот срок уже прошёл" in src
    assert "MAX_DEFER_DAYS" in src and "переносить незачем" in src
    assert "Некорректный срок" in src
    assert 'log.exception("promise_defer uid=%s id=%s", uid, pid)' in src
    assert "Обещание не найдено или уже закрыто" in src, \
        "чужое, закрытое и несуществующее отвечают одинаково"
    assert MAX_DEFER_DAYS == 90


def test_кнопка_стоит_рядом_со_сделано():
    assert 'onclick="promiseDefer(' in SCREEN
    done = SCREEN.index("'done\\')\">Сделано")
    defer = SCREEN.index('promiseDefer(')
    drop = SCREEN.index("'cancelled\\')\">Снять")
    assert done < defer < drop, "перенос между «Сделано» и «Снять»"


def test_перенос_предлагает_сроки_и_свою_дату():
    box = _js("promiseDefer")
    assert "prDeferIn(' + Number(id)" in box and 'type="datetime-local"' in box
    assert "box.remove(); return;" in box, "второе нажатие закрывает панель"
    assert 'data-pr="' in SCREEN, "панель открывается в своей строке"
    at = _js("prDeferAt")
    assert "localToUtcIso(v)" in at, "наивное локальное время легло бы как UTC"
    assert "Укажите дату и время" in at
    send = _js("_prDeferSend")
    assert "'/api/miniapp/promises/' + Number(id) + '/defer'" in send
    assert "Срок не перенесён" in send, "молчание читается как «перенёс»"
    assert "return loadPromises();" in send


# ── Против настоящей базы: перенос двигает срок и не трогает закрытые ──

import asyncio  # noqa: E402
import os  # noqa: E402

import pytest  # noqa: E402

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 993_696


@pytest.fixture(scope="module")
def pool():
    if not DSN:
        pytest.skip("нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")
    import asyncpg

    loop = asyncio.new_event_loop()
    # asyncpg берёт текущий цикл потока: без set_event_loop тест молча
    # пропускается, то есть не проверяет ничего.
    asyncio.set_event_loop(loop)
    try:
        p = loop.run_until_complete(asyncpg.create_pool(DSN, min_size=1, max_size=2))
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Postgres по INFRAGRAM_TEST_DSN недоступен: {str(exc)[:120]}")
    def _clean():
        loop.run_until_complete(p.execute(
            "DELETE FROM crm_promises WHERE owner_id=$1", OWNER))
        loop.run_until_complete(p.execute(
            "DELETE FROM unified_contacts WHERE owner_id=$1", OWNER))

    _clean()
    yield p, loop
    _clean()
    loop.run_until_complete(p.close())


def test_перенос_двигает_срок_и_щадит_закрытые(pool):
    from services import crm_promises as cp

    p, loop = pool

    async def body():
        cid = await p.fetchval(
            "INSERT INTO unified_contacts(owner_id, telegram_user_id, first_name) "
            "VALUES($1, 7700000696, 'Анна') RETURNING id", OWNER)
        await p.execute(
            "INSERT INTO crm_promises"
            "(owner_id, contact_id, who, text, due_at, status, fingerprint) "
            "VALUES($1,$2,'us','перезвонить', NOW() + interval '1 day', 'open', 'fp-open'),"
            "      ($1,$2,'us','отгрузить', NOW() + interval '1 day', 'done', 'fp-done')",
            OWNER, cid)
        rows = await p.fetch(
            "SELECT id, status FROM crm_promises WHERE owner_id=$1 ORDER BY id", OWNER)
        opened = next(r["id"] for r in rows if r["status"] == "open")
        closed = next(r["id"] for r in rows if r["status"] == "done")
        import datetime as dt

        when = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=5)
        moved = await cp.defer(p, OWNER, opened, when)
        refused = await cp.defer(p, OWNER, closed, when)
        # Чужое обещание не двигается даже с верным номером.
        alien = await cp.defer(p, OWNER + 1, opened, when)
        after = {r["id"]: r for r in await p.fetch(
            "SELECT id, due_at, status FROM crm_promises WHERE owner_id=$1", OWNER)}
        return moved, refused, alien, after, opened, closed, when

    moved, refused, alien, after, opened, closed, when = loop.run_until_complete(body())
    assert moved is True and refused is False and alien is False
    assert abs((after[opened]["due_at"] - when).total_seconds()) < 2
    assert after[opened]["status"] == "open", "обещание осталось обещанием"
    assert (after[closed]["due_at"] - when).total_seconds() < -3 * 86400, \
        "у закрытого срок не сдвинулся"
