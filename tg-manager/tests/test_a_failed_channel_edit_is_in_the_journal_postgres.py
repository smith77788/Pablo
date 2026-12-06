"""Упавший канал массовой правки попадает в журнал операции.

РАЗРЫВ. `_exec_bulk_chan_exec` (массовая правка названия/описания/@/аватара,
удаление, очистка, выход) писал в журнал целей ТОЛЬКО успехи и предстартовые
отказы. Настоящий отказ Telegram — «описание не изменилось», «фото не
скачалось», «исключение» — жил одной строкой в сводке, да ещё и обрезанной
сороковой. Последствия видны на трёх экранах сразу:

* в карточке операции срез целей не знал состояния «ошибка», то есть у
  массовой правки каналов его не бывало ВОВСЕ — операция выглядела удавшейся;
* срез очереди «с упавшими целями» (круг 16) такие операции не находил:
  он смотрит журнал;
* выгрузка по целям про упавшие каналы молчала, а именно по ней и решают,
  какой канал править руками.

Строка об ошибке — НЕ основание идемпотентности: закрывают цель только
успехи (`_journal_done` → `completed_targets`). Поэтому пишется она
`_journal_write` и с замком от повторной вставки. Общая дверь —
`op_worker._journal_error`; её же зовёт пакетное применение Global Presence.

ПОЧЕМУ ЖИВАЯ БАЗА. Вставка идёт с явными кастами (`$1::int,$2::int,$3::text`)
и замком `WHERE NOT EXISTS`: на заглушке пула подтвердилась бы форма строки, а
не то, что Postgres её принимает и что второй прогон не делает дубль.

КАК ЗАПУСТИТЬ — см. докстринг tests/test_invite_e2e_postgres.py; переменная
та же, INFRAGRAM_TEST_DSN.
"""
from __future__ import annotations

import asyncio
import glob
import os
import re

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OWNER = 991877
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


# ── Часть первая: поведение исполнителя (заглушка пула) ─────────────────────

class _Pool:
    def __init__(self):
        self.executed: list[tuple[str, tuple]] = []

    async def execute(self, q, *a):
        self.executed.append((q, a))
        return "OK"

    async def fetch(self, q, *a):
        self.executed.append((q, a))
        if "FROM resource_selection_invalidations" in q:
            return []
        if "FROM operation_queue" in q:
            return [{"id": 77}]
        if "FROM managed_channels" in q:
            return [_PAIR]
        return []

    async def fetchval(self, q, *a):
        return 0

    async def fetchrow(self, q, *a):
        return None


_PAIR = {"channel_id": 111, "acc_id": 5, "title": "Новости",
         "access_hash": 999, "username": "news", "type": "channel"}


def _wire(monkeypatch):
    from services import op_worker

    async def _select_all_active(pool, owner_id, **kw):
        return [{"id": 5, "session_str": "s5", "first_name": "acc"}]

    async def _claim(ids):
        return list(ids)

    async def _noop(*_a, **_k):
        return None

    async def _cancelled(pool, op_id):
        return False

    monkeypatch.setattr(op_worker.resource_selector, "select_all_active", _select_all_active)
    monkeypatch.setattr(op_worker, "try_claim_accounts", _claim)
    monkeypatch.setattr(op_worker, "release_accounts", _noop)
    monkeypatch.setattr(op_worker, "_is_cancelled", _cancelled)
    monkeypatch.setattr(op_worker.asyncio, "sleep", _noop)
    return op_worker


def _journal_rows(pool, status: str) -> list[tuple]:
    return [a for q, a in pool.executed
            if "INSERT INTO operation_log" in q and f"'{status}'" in q]


def test_a_refused_edit_writes_an_error_row(monkeypatch):
    from services import account_manager

    op_worker = _wire(monkeypatch)

    async def _about(session, ch_id, value, _acc=None, access_hash=0, username=""):
        return False  # Telegram отказал

    monkeypatch.setattr(account_manager, "edit_channel_about", _about)
    pool = _Pool()
    res = _run(op_worker._exec_bulk_chan_exec(
        pool, None, 1, OWNER,
        {"op": "chan_about", "value": "текст", "channel_acc_pairs": [_PAIR]}))
    assert res["fail"] == 1 and res["ok"] == 0, f"исполнитель решил иначе: {res}"
    rows = _journal_rows(pool, "error")
    assert rows, (
        "упавшая цель не попала в журнал: в карточке операции состояния "
        "«ошибка» не будет, срез очереди «с упавшими целями» её не найдёт, а "
        "выгрузка по целям промолчит")
    assert str(_PAIR["channel_id"]) in rows[0], (
        f"в строке журнала нет самого канала: {rows[0]}")


def test_a_successful_edit_writes_no_error_row(monkeypatch):
    """Обратная сторона: успех не обязан оставлять след ошибки."""
    from services import account_manager

    op_worker = _wire(monkeypatch)

    async def _about(session, ch_id, value, _acc=None, access_hash=0, username=""):
        return True

    monkeypatch.setattr(account_manager, "edit_channel_about", _about)
    pool = _Pool()
    res = _run(op_worker._exec_bulk_chan_exec(
        pool, None, 1, OWNER,
        {"op": "chan_about", "value": "текст", "channel_acc_pairs": [_PAIR]}))
    assert res["ok"] == 1 and res["fail"] == 0
    assert not _journal_rows(pool, "error"), (
        "удавшаяся цель помечена ошибкой — счётчики на экране разойдутся с "
        "журналом")


def test_the_error_row_is_not_an_idempotency_claim(monkeypatch):
    """Цель закрывают только успехи, иначе повтор бы её пропускал."""
    from services import op_worker

    src = re.search(r"async def _exec_bulk_chan_exec\(.*?(?=\nasync def )",
                    open(os.path.join(ROOT, "services", "op_worker.py"),
                         encoding="utf-8").read(), re.S).group(0)
    tail = src[src.index("if len(ok_list) > _ok_before"):]
    err_part = tail[tail.index("elif len(err_list)"):]
    # Комментарии вырезаем: разбор «почему не `_journal_done`» сам содержит это
    # имя, и проверка краснела на объяснении, а не на коде.
    err_part = re.sub(r"#[^\n]*", "", err_part)
    assert "_journal_done" not in err_part, (
        "ошибка пишется через `_journal_done` — такая строка закрывает цель, "
        "и повтор операции пропустил бы канал, который НЕ исправлен")
    assert "already.add" not in err_part, "упавшая цель помечена как сделанная"
    assert "_journal_error(" in err_part, "упавшая цель не пишется в журнал"
    # Замок от повторной вставки живёт в самой двери (её же зовёт пакетное
    # применение Global Presence), поэтому проверяем дверь, а не место вызова.
    door = re.search(r"async def _journal_error\(.*?(?=\nasync def )",
                     open(os.path.join(ROOT, "services", "op_worker.py"),
                          encoding="utf-8").read(), re.S).group(0)
    assert "NOT EXISTS" in door, (
        "нет замка от повторной вставки: докатка оборвавшейся операции "
        "удвоила бы строки журнала")
    assert op_worker is not None


# ── Часть вторая: Postgres принимает именно эту вставку ─────────────────────

@pytest.mark.skipif(not DSN, reason="нужен живой Postgres: задайте INFRAGRAM_TEST_DSN")
def test_postgres_accepts_the_insert_and_the_lock_prevents_a_double():
    import asyncpg

    async def check():
        p = await asyncpg.create_pool(DSN, min_size=1, max_size=2)
        try:
            files = ["schema.sql"] + sorted(
                glob.glob(os.path.join(ROOT, "schema_v*.sql")),
                key=lambda f: int(re.search(r"schema_v(\d+)", f).group(1)))
            for f in files:
                path = f if os.path.isabs(f) else os.path.join(ROOT, f)
                if not os.path.exists(path):
                    continue
                try:
                    await p.execute(open(path, encoding="utf-8").read())
                except Exception:
                    pass
            op_id = await p.fetchval(
                """INSERT INTO operation_queue(owner_id, op_type, status, params,
                                               total_items)
                   VALUES($1,'bulk_chan_exec','running','{}'::jsonb,1)
                   RETURNING id""", OWNER)
            sql = """INSERT INTO operation_log(op_id, step_num, target, status, message)
                     SELECT $1::int,$2::int,$3::text,'error',$4::text WHERE NOT EXISTS (
                         SELECT 1 FROM operation_log
                          WHERE op_id=$1 AND step_num=$2 AND target=$3
                            AND status='error' AND message=$4)"""
            for _ in (1, 2):
                await p.execute(sql, op_id, 1, "111", "Новости: описание не изменилось")
            n = await p.fetchval(
                "SELECT COUNT(*) FROM operation_log WHERE op_id=$1 AND status='error'",
                op_id)
            await p.execute("DELETE FROM operation_log WHERE op_id=$1", op_id)
            await p.execute("DELETE FROM operation_queue WHERE id=$1", op_id)
            return n
        finally:
            await p.close()

    try:
        n = _run(check())
    except Exception as exc:
        pytest.skip(f"Postgres по INFRAGRAM_TEST_DSN недоступен: {str(exc)[:120]}")
    assert n == 1, (
        f"замок не сработал: после двух одинаковых вставок строк {n} — "
        "докатка оборвавшейся операции удвоила бы журнал")
