"""У простой сделки появляется напоминание — и оно правда приходит.

Доска показывала «⏳ 21 дн. без движения» и давала написать клиенту, но
назначить возврат к сделке было нечем: напоминание жило только у карточки
клиента (contact_crm), а у простой сделки карточки может не быть вовсе.
Продавец держал это в голове (docs/INTENT.md, пункты 2, 5, 8).
"""
from __future__ import annotations

import asyncio
import os
import pathlib

import pytest

from services.mini_app_deals_board import _DEAL_COLUMNS, deal_payload
from tests.miniapp_source import api_function, api_routes

ROOT = pathlib.Path(__file__).resolve().parents[1]
DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 993_695
SCREEN = (ROOT / "mini_app" / "screens" / "deals_board.js").read_text(encoding="utf-8")


def _js(name: str) -> str:
    i = SCREEN.index("function " + name + "(")
    return SCREEN[i:SCREEN.index("\n}", i)]


def test_миграция_есть_и_зафиксирована():
    sql = (ROOT / "schema_v695_deal_reminders.sql").read_text(encoding="utf-8")
    assert "ADD COLUMN IF NOT EXISTS next_reminder_at" in sql
    assert "ADD COLUMN IF NOT EXISTS reminder_sent_at" in sql, \
        "без своей отметки перенос срока нечем взвести"
    assert "schema_v695_deal_reminders.sql" in (ROOT / "schema_checksums.txt").read_text()


def test_доска_отдаёт_срок_карточке():
    assert "d.next_reminder_at" in _DEAL_COLUMNS
    row = {"id": 7, "title": "Поставка", "stage": "lead", "value": 1, "currency": "RUB",
           "contact": "", "notes": "", "updated_at": None,
           "next_reminder_at": None, "next_reminder_text": "перезвонить"}
    assert deal_payload(row, "RUB")["next_reminder_at"] is None
    assert deal_payload(row, "RUB")["next_reminder_text"] == "перезвонить"


def test_дверь_есть_и_она_пишущая():
    assert "/api/miniapp/crm/deal/{deal_id}/reminder" in api_routes()


def test_ручка_не_принимает_прошлое_и_взводит_перенос():
    src = api_function("crm_deal_reminder")
    assert "Этот срок уже прошёл" in src, \
        "цикл доставки старое не шлёт — молча принять значит соврать"
    assert "reminder_sent_at=NULL" in src, "перенесённое напоминание не придёт никогда"
    assert 'return _err("Не найдено", 404)' in src and "owner_id=$2" in src
    assert "Некорректная дата напоминания" in src
    assert 'log.exception("crm_deal_reminder uid=%s deal=%s", uid, deal_id)' in src
    assert "_deal_note(" in src, "действие видно в истории сделки"


def test_текст_напоминания_экранирует_введённое():
    from services import crm_reminders as cr

    text = cr.deal_reminder_text({"title": "<b>Трубы</b>", "next_reminder_text": "Счёт & акт",
                                  "contact": "@ivan", "stage": "proposal"})
    assert "&lt;b&gt;Трубы&lt;/b&gt;" in text and "Счёт &amp; акт" in text
    assert "Клиент: @ivan" in text and "Этап: Предложение" in text
    assert cr.deal_reminder_text({}).startswith("⏰ <b>Напоминание по сделке</b>: Сделка без названия")


def test_выборка_сделок_такая_же_строгая():
    from services import crm_reminders as cr

    sql = cr._CLAIM_DEALS_SQL
    assert "FOR UPDATE SKIP LOCKED" in sql, "два процесса пришлют одно напоминание дважды"
    assert "d.reminder_sent_at < d.next_reminder_at" in sql, "перенос напоминания его не взводит"
    assert "INTERVAL '2 days'" in sql, "после простоя придёт пачка старых напоминаний"
    # Тот же обход, а не второй цикл со своими правилами.
    import inspect
    assert "_deliver_due_deals(pool)" in inspect.getsource(cr.deliver_due)


def test_очередь_не_взяла_пометка_снимается(monkeypatch):
    from services import crm_reminders as cr
    from services import notify_outbox

    class _Pool:
        def __init__(self):
            self.executed = []

        async def fetch(self, q, *a):
            return [{"id": 7, "owner_id": 1, "title": "Трубы"}] if "crm_deals" in q else []

        async def execute(self, q, *a):
            self.executed.append((q, a))
            return "UPDATE 1"

    async def enqueue(*_a, **_kw):
        return False

    monkeypatch.setattr(notify_outbox, "enqueue", enqueue)
    monkeypatch.setattr(cr, "_deal_markup", lambda rid=0: None)
    pool = _Pool()
    assert asyncio.run(cr._deliver_due_deals(pool)) == 0
    assert pool.executed and pool.executed[0][1] == (7,), "непринятое напоминание потеряно"


def test_экран_показывает_срок_и_отбирает_по_нему():
    assert "⏰ ' +\n        (new Date(d.next_reminder_at) <= new Date() ? 'Пора: ' : '')" in SCREEN
    # Отбор «⏰ Пора» делает сервер (DUE_DEALS_WHERE), и простые сделки в него
    # входят наравне с карточками контактов.
    from services.mini_app_deals_board import DUE_DEALS_WHERE
    assert "d.next_reminder_at" in DUE_DEALS_WHERE
    assert "isDeal ||" not in _js("_dkMatch"), "простая сделка больше не исключение"


def test_окно_сделки_ставит_и_снимает_напоминание():
    assert "_dkRemindHtml(id, d) +" in SCREEN
    box = _js("_dkRemindHtml")
    assert 'id="dkRemindAt"' in box and 'id="dkRemindText"' in box
    assert "dkRemindIn(1)" in box and "dkRemindIn(7)" in box
    assert "dkDropRemind(" in box, "поставленное надо чем-то снимать"
    save = _js("dkSaveRemind")
    assert "localToUtcIso(at)" in save, "наивное локальное время легло бы как UTC"
    assert "Укажите дату и время" in save
    put = _js("_dkPutRemind")
    assert "method: 'PUT'" in put and "/reminder" in put
    assert "Напоминание не сохранилось" in put


@pytest.fixture(scope="module")
def pool():
    if not DSN:
        pytest.skip("нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")
    import asyncpg

    loop = asyncio.new_event_loop()
    # asyncpg берёт текущий цикл потока: без set_event_loop он не находит наш
    # и тест молча пропускается, то есть проверка ничего не проверяет.
    asyncio.set_event_loop(loop)
    try:
        p = loop.run_until_complete(asyncpg.create_pool(DSN, min_size=1, max_size=2))
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Postgres по INFRAGRAM_TEST_DSN недоступен: {str(exc)[:120]}")
    loop.run_until_complete(p.execute("DELETE FROM crm_deals WHERE owner_id=$1", OWNER))
    yield p, loop
    loop.run_until_complete(p.execute("DELETE FROM crm_deals WHERE owner_id=$1", OWNER))
    loop.run_until_complete(p.close())


def test_напоминание_по_сделке_приходит_один_раз(pool, monkeypatch):
    from services import crm_reminders as cr
    from services import notify_outbox

    p, loop = pool
    sent: list[str] = []

    async def enqueue(_pool, uid, pref, text, markup=None, **kw):
        if uid == OWNER:
            sent.append(text)
        return True

    monkeypatch.setattr(notify_outbox, "enqueue", enqueue)
    monkeypatch.setattr(cr, "_deal_markup", lambda rid=0: None)
    loop.run_until_complete(p.execute(
        "INSERT INTO crm_deals(owner_id, title, stage, value, currency, "
        "next_reminder_at, next_reminder_text) "
        "VALUES($1,'Поставка труб','lead',10,'RUB', NOW() - interval '5 minutes', 'Отправить счёт')",
        OWNER))
    loop.run_until_complete(cr.deliver_due(p))
    loop.run_until_complete(cr.deliver_due(p))
    mine = [t for t in sent if "Поставка труб" in t]
    assert len(mine) == 1, "напоминание не пришло или пришло дважды"
    assert "Отправить счёт" in mine[0]

    # Перенос на будущее взводит заново, но раньше срока не шлёт.
    loop.run_until_complete(p.execute(
        "UPDATE crm_deals SET next_reminder_at = NOW() + interval '1 hour' WHERE owner_id=$1", OWNER))
    loop.run_until_complete(cr.deliver_due(p))
    assert len([t for t in sent if "Поставка труб" in t]) == 1

    # А когда перенесённый срок наступит, напоминание приходит снова: это уже
    # другое напоминание, и отметка отправки его не глушит. Срок ставим на
    # секунду вперёд — ПОЗЖЕ отметки, иначе это был бы перенос в прошлое, и
    # глушить такое правильно.
    loop.run_until_complete(p.execute(
        "UPDATE crm_deals SET next_reminder_at = NOW() + interval '1 second' WHERE owner_id=$1", OWNER))
    loop.run_until_complete(asyncio.sleep(1.5))
    loop.run_until_complete(cr.deliver_due(p))
    assert len([t for t in sent if "Поставка труб" in t]) == 2
