"""Упавший объект пакетного применения Global Presence виден поимённо.

РАЗРЫВ. `_exec_gp_bulk_apply` (описания, аватары, пост с закрепом, назначение
админом, доназначение username у объектов проекта) писал в журнал целей
ТОЛЬКО успехи. Неудача объекта превращалась в `failed += 1`, то есть в сводку
«ошибок: 7» — и узнать, КАКИЕ семь каналов из восьмисот остались без
оформления и почему, было негде:

* срез целей в карточке операции состояния «ошибка» у этого типа не знал
  вовсе — операция читалась как удавшаяся;
* срез очереди «с упавшими целями» такие операции не находил: он смотрит
  журнал, а не сводку;
* выгрузка по целям про них молчала, а именно по ней и решают, какой объект
  доделать руками.

Строка об ошибке НЕ закрывает цель: закрывают только успехи
(`_journal_done` → `completed_steps`), иначе повторный прогон пропустил бы
ровно тот объект, который и не оформлен. Поэтому общая дверь
`_journal_error` пишет `_journal_write` и с замком `WHERE NOT EXISTS`.
"""
from __future__ import annotations

import asyncio
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OWNER = 991878
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


_TARGET = {
    "id": 4242, "plan_id": 7, "result_asset_id": -1001, "access_hash": 55,
    "planned_name": "Новости Москвы", "planned_about": "описание",
    "selected_account_id": 5, "avatar_seed": 1, "avatar_style": None,
    "city_slug": "msk", "country": "RU", "country_code": "RU",
    "region": "", "role": "news", "final_username": None,
}


class _Pool:
    """Заглушка пула: запоминает всё, что в неё писали."""

    def __init__(self):
        self.executed: list[tuple[str, tuple]] = []

    async def execute(self, q, *a):
        self.executed.append((q, a))
        return "OK"

    async def fetch(self, q, *a):
        self.executed.append((q, a))
        if "FROM global_presence_targets" in q:
            return [_TARGET]
        return []

    async def fetchval(self, q, *a):
        return 0

    async def fetchrow(self, q, *a):
        if "FROM global_presence_plans" in q:
            return {"avatar_style": None, "username_pool": None, "channel_source": "new"}
        return None


def _wire(monkeypatch):
    from services import op_worker

    async def _select_all_active(pool, owner_id, **kw):
        return [{"id": 5, "session_str": "s5", "first_name": "acc"}]

    async def _claim(ids):
        return list(ids)

    async def _noop(*_a, **_k):
        return None

    async def _false(*_a, **_k):
        return False

    async def _settled(pool, op_id):
        return set()

    monkeypatch.setattr(op_worker.resource_selector, "select_all_active", _select_all_active)
    monkeypatch.setattr(op_worker, "try_claim_accounts", _claim)
    monkeypatch.setattr(op_worker, "release_accounts", _noop)
    monkeypatch.setattr(op_worker, "_is_cancelled", _false)
    monkeypatch.setattr(op_worker, "completed_steps", _settled)
    monkeypatch.setattr(op_worker._infra_mem, "is_account_quarantined", _false)
    monkeypatch.setattr(op_worker.asyncio, "sleep", _noop)
    return op_worker


def _journal_rows(pool, status: str) -> list[tuple]:
    return [a for q, a in pool.executed
            if "INSERT INTO operation_log" in q and f"'{status}'" in q]


def _apply(monkeypatch, ok: bool):
    from services import account_manager

    op_worker = _wire(monkeypatch)

    async def _about(session, ch_id, value, _acc=None, access_hash=0, username=""):
        return ok

    monkeypatch.setattr(account_manager, "edit_channel_about", _about)
    pool = _Pool()
    res = _run(op_worker._exec_gp_bulk_apply(
        pool, None, 1, OWNER, {"plan_id": 7, "action": "about",
                               "about_template": "Новости {{CITY_GEN}}"}))
    return pool, res


def test_a_refused_about_writes_an_error_row(monkeypatch):
    pool, res = _apply(monkeypatch, ok=False)
    assert res["fail"] == 1, f"исполнитель решил иначе: {res}"
    rows = _journal_rows(pool, "error")
    assert rows, (
        "упавший объект не попал в журнал: в карточке операции состояния "
        "«ошибка» не будет, срез очереди «с упавшими целями» её не найдёт, а "
        "выгрузка по целям промолчит")
    flat = " ".join(str(x) for x in rows[0])
    assert str(_TARGET["result_asset_id"]) in flat, (
        f"в строке журнала нет самого объекта: {rows[0]}")
    assert "описание" in flat, f"в строке нет причины отказа: {rows[0]}"


def test_a_successful_about_writes_no_error_row(monkeypatch):
    """Обратная сторона: успех не обязан оставлять след ошибки."""
    pool, res = _apply(monkeypatch, ok=True)
    assert res["fail"] == 0 and res["ok"] >= 1, f"исполнитель решил иначе: {res}"
    assert not _journal_rows(pool, "error"), (
        "удавшийся объект помечен ошибкой — счётчики на экране разойдутся "
        "с журналом")
    assert _journal_rows(pool, "ok"), "успех не отмечен — повтор переделает объект"


def _src(name: str) -> str:
    text = open(os.path.join(ROOT, "services", "op_worker.py"), encoding="utf-8").read()
    body = re.search(rf"async def {name}\(.*?(?=\nasync def )", text, re.S).group(0)
    # Комментарии вырезаем: разбор «почему не `_journal_done`» сам содержит
    # это имя, и проверка краснела бы на объяснении, а не на коде.
    return re.sub(r"#[^\n]*", "", body)


def test_the_error_row_is_not_an_idempotency_claim():
    """Цель закрывают только успехи, иначе повтор бы её пропускал."""
    err_part = _src("_exec_gp_bulk_apply")
    err_part = err_part[err_part.index("if item_failed:"):]
    # Срез — РОВНО ветка отказа: следом идёт ветка успеха, и она
    # обязана звать `_journal_done`.
    err_part = err_part[:err_part.index("elif action != ")]
    assert "_journal_error(" in err_part, "упавший объект не пишется в журнал"
    assert "_journal_done" not in err_part, (
        "ошибка пишется через `_journal_done` — такая строка закрывает цель, "
        "и повтор операции пропустил бы объект, который НЕ оформлен")


def test_the_shared_door_holds_the_lock():
    """Замок от повторной вставки живёт в самой двери."""
    door = _src("_journal_error")
    assert "NOT EXISTS" in door, (
        "нет замка от повторной вставки: докатка оборвавшейся операции "
        "удвоила бы строки журнала")
    assert "'error'" in door, "дверь пишет не состояние ошибки"
    assert "_journal_write(" in door, (
        "потеря строки об ошибке должна быть громкой, как у остальных отметок")
