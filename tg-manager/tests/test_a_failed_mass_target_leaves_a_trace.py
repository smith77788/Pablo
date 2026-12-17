"""Упавшая цель массовой операции обязана оставить след ПОИМЁННО.

РАЗРЫВ. Исполнители писали в журнал целей успехи и молчали об отказах, и
владелец получал сводку вида «создано каналов 3» из пяти или «ошибок: 7» из
восьмисот. Какие именно объекты не сделаны и почему — узнать было негде:
срез целей в карточке операции, срез очереди «с упавшими целями» и выгрузка
по целям читают ЖУРНАЛ, а не сводку.

Здесь две проверки.

1. Поведение `_exec_community_add_channel`: отказ Телеграма на имени топика
   не оставлял ни строки — ни в журнале, ни даже в счётчике сводки.
2. Храповик на весь слой: исполнитель, который пишет успехи, обязан
   оставлять след и об отказе. След не обязан быть журналом — у четырёх
   исполнителей он в своей предметной таблице, и каждое такое исключение
   названо в `_TRACE_ELSEWHERE` вместе с доказательством в коде. Новый
   исполнитель, который про отказ молчит, краснит этот файл.

Строка об ошибке цель НЕ закрывает: закрывают только успехи
(`_journal_done`), иначе повтор пропустил бы объект, который и не сделан.
"""
from __future__ import annotations

import asyncio
import os
import re
from tests.worker_source import worker_source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OWNER = 991879
_LOOP: "asyncio.AbstractEventLoop | None" = None


def _run(coro):
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
        asyncio.set_event_loop(_LOOP)
    return _LOOP.run_until_complete(coro)


# ── Часть первая: отказ на имени топика ─────────────────────────────────────

class _Pool:
    def __init__(self):
        self.executed: list[tuple[str, tuple]] = []

    async def execute(self, q, *a):
        self.executed.append((q, a))
        return "OK"

    async def fetch(self, q, *a):
        self.executed.append((q, a))
        return []

    async def fetchval(self, q, *a):
        return 0

    async def fetchrow(self, q, *a):
        return None


def _journal_rows(pool, status: str) -> list[tuple]:
    return [a for q, a in pool.executed
            if "INSERT INTO operation_log" in q and f"'{status}'" in q]


def _node_run(monkeypatch, ok: bool):
    from services import nodes_engine, op_worker

    async def _create(pool, bot, owner_id, node_id, name):
        return {"tg_topic_id": 5, "name": name} if ok else None

    async def _false(*_a, **_k):
        return False

    async def _noop(*_a, **_k):
        return None

    async def _settled(pool, op_id):
        return set()

    monkeypatch.setattr(nodes_engine, "create_community_channel", _create)
    monkeypatch.setattr(op_worker, "_is_cancelled", _false)
    monkeypatch.setattr(op_worker, "completed_steps", _settled)
    monkeypatch.setattr(op_worker.asyncio, "sleep", _noop)
    pool = _Pool()
    res = _run(op_worker._exec_community_add_channel(
        pool, None, 1, OWNER, {"node_id": 9, "names": ["Новости", "Афиша"]}))
    return pool, res


def test_a_refused_topic_name_is_named(monkeypatch):
    pool, res = _node_run(monkeypatch, ok=False)
    rows = _journal_rows(pool, "error")
    assert len(rows) == 2, (
        f"отказ на имени топика не попал в журнал (строк: {len(rows)}): срез "
        "целей карточки покажет пустоту, а владелец не узнает, какие имена "
        "перезапускать")
    flat = " ".join(str(x) for x in rows[0])
    assert "Новости" in flat, f"в строке журнала нет самого имени: {rows[0]}"
    assert res.get("fail") == 2, (
        f"сводка не считает отказы честно: {res}")
    assert "не создано 2" in res["summary"], (
        f"сводка читается как успех: {res['summary']}")


def test_created_topics_write_no_error_row(monkeypatch):
    """Обратная сторона: удавшийся топик не помечается ошибкой."""
    pool, res = _node_run(monkeypatch, ok=True)
    assert res["created"] == 2 and res.get("fail") == 0, f"исполнитель решил иначе: {res}"
    assert not _journal_rows(pool, "error"), "удавшийся топик помечен ошибкой"
    assert _journal_rows(pool, "ok"), "успех не отмечен — повтор создаст топик второй раз"


# ── Часть вторая: храповик на весь слой ─────────────────────────────────────

# Исполнители, у которых след об отказе живёт НЕ в журнале целей. Каждому —
# своё доказательство в коде: не «мы так решили», а строка, которая обязана
# в нём быть. Пропадёт она — пропадёт и исключение.
_TRACE_ELSEWHERE = {
    # Цель плана закрывается на месте: status='failed' + честный error_message,
    # и ровно это показывает экран плана присутствия.
    "_exec_global_presence_channel": "error_message=",
    "_exec_global_presence_bot": "error_message=",
    # Своя предметная таблица: niche_radar.log_action(..., status="error") с
    # id ресурса и причиной; её читает журнал кампании ниши.
    "_exec_niche_presence": 'status="error"',
    # Отчёт по каждой цели отдельной строкой со статусом (🔴 — удар не прошёл).
    "_exec_strike": "format_strike_summary",
}

_ERROR_TRACE = ("_journal_error(", "'error'", '"error"', "'skip'")


def _executors() -> dict[str, str]:
    text = worker_source()  # ядро и драйверы (R7)
    out: dict[str, str] = {}
    for m in re.finditer(r"async def (_exec_[a-z0-9_]+)\(.*?(?=\nasync def |\Z)", text, re.S):
        # Комментарии вырезаем: разбор «почему не журнал» сам содержит нужные
        # слова, и храповик зеленел бы на объяснении, а не на коде.
        out[m.group(1)] = re.sub(r"#[^\n]*", "", m.group(0))
    return out


def _wins_without_losses(bodies: dict[str, str]) -> list[str]:
    bad = []
    for name, body in bodies.items():
        if "_journal_done(" not in body and "journal_cb" not in body:
            continue
        if any(t in body for t in _ERROR_TRACE):
            continue
        proof = _TRACE_ELSEWHERE.get(name)
        if proof and proof in body:
            continue
        bad.append(name)
    return bad


def test_the_measurer_sees_a_healthy_executor():
    """Пробник: заведомо исправный исполнитель храповику не попадается."""
    bodies = _executors()
    assert "_exec_bulk_chan_exec" in bodies, "измеритель не нашёл исполнителей вовсе"
    assert "_exec_bulk_chan_exec" not in _wins_without_losses(bodies), (
        "храповик краснит исполнителя, который пишет и успех, и ошибку — "
        "сломан сам измеритель, а не код")
    fake = {"_exec_fake": "await _journal_done(pool, op_id, 1, 'x')\nfailed += 1\n"}
    assert _wins_without_losses(fake) == ["_exec_fake"], (
        "храповик не видит исполнителя, который пишет только успехи")


def test_an_executor_that_journals_wins_also_records_losses():
    bad = _wins_without_losses(_executors())
    assert not bad, (
        "эти исполнители пишут в журнал успехи и молчат об отказах: "
        f"{', '.join(sorted(bad))}. Владелец увидит сводку «ошибок: N» и не "
        "узнает, какие цели не сделаны: срез целей, срез очереди «с упавшими "
        "целями» и выгрузка читают журнал. Пишите отказ через "
        "`_journal_error` (цель он не закрывает), а если след живёт в своей "
        "таблице — внесите исполнителя в `_TRACE_ELSEWHERE` с доказательством")


def test_the_allow_list_has_no_stale_entries():
    """Исключение, потерявшее доказательство, — не исключение."""
    bodies = _executors()
    for name, proof in _TRACE_ELSEWHERE.items():
        assert name in bodies, f"{name} больше нет — уберите его из _TRACE_ELSEWHERE"
        assert proof in bodies[name], (
            f"{name}: доказательство следа «{proof}» из кода пропало — либо "
            "вернулось молчание об отказах, либо запись устарела")
