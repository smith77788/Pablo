"""Просьбу «не писать» видно в списке разговоров, а не только внутри переписки.

Очередь разбирают по списку: отказ в нём ничем не отличался от вопроса о цене,
и чтобы его заметить, разговор надо было открыть.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from services import refusal_words as rw

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "mini_app" / "screens" / "crm_inbox.js").read_text("utf-8")
CRM = (ROOT / "services" / "mini_app_crm.py").read_text("utf-8")


class _Pool:
    """Реестр отказов: один человек в нём есть, остальных нет."""

    def __init__(self, rows=(("7001",),), fail=False):
        self._rows, self._fail = rows, fail

    async def execute(self, *_a, **_k):
        if self._fail:
            raise RuntimeError("база молчит")
        return "CREATE TABLE"

    async def fetch(self, *_a, **_k):
        if self._fail:
            raise RuntimeError("база молчит")
        return [{"target": t[0]} for t in self._rows]


def _run(coro):
    return asyncio.run(coro)


def _threads():
    return [
        {"peer_user_id": 7001, "last_text": "стоп"},              # уже в реестре
        {"peer_user_id": 7002, "last_text": "больше не пишите"},   # ещё нет
        {"peer_user_id": 7003, "last_text": "а сколько стоит?"},   # не отказ
    ]


def test_метка_ставится_по_той_же_реплике_что_видна_в_строке():
    ts = _threads()
    _run(rw.mark_threads(_Pool(), 1, ts))
    assert ts[1].get("refusal") is True
    assert "refusal" not in ts[2] and "opted_out" not in ts[2]


def test_кто_уже_в_реестре_тому_метка_спокойная():
    ts = _threads()
    _run(rw.mark_threads(_Pool(), 1, ts))
    assert ts[0].get("opted_out") is True, "про отмеченного не кричим"
    assert "refusal" not in ts[0]


def test_сбой_чтения_реестра_не_красит_никого():
    # strict=True выбран намеренно: при сбое реестр считается НЕ прочитанным, а
    # не пустым, иначе метка «просит не писать» встала бы и тем, кого оператор
    # уже отметил.
    ts = _threads()
    _run(rw.mark_threads(_Pool(fail=True), 1, ts))
    assert all("refusal" not in t for t in ts), (
        "не зная реестра, нельзя кричать про уже отмеченных")


def test_пустой_список_не_ходит_в_базу():
    class _Boom:
        async def execute(self, *_a, **_k):
            raise AssertionError("лишний запрос в базу")

        async def fetch(self, *_a, **_k):
            raise AssertionError("лишний запрос в базу")
    _run(rw.mark_threads(_Boom(), 1, []))
    _run(rw.mark_threads(_Boom(), 1, [{"peer_user_id": 1, "last_text": "привет"}]))


def test_список_зовёт_мерку_и_не_роняется_об_неё():
    body = CRM[CRM.index("money_first(out.get(\"threads\")"):][:900]
    assert "_rw.mark_threads(pool, uid, out.get(\"threads\") or [])" in body
    assert "log.warning" in body, "сбой мерки не роняет список"
    assert "_coo.add" not in body and "INSERT" not in body, (
        "в реестр вносит тап оператора, а не список")


def test_строка_списка_показывает_обе_метки():
    assert "_ibRefusalBadge(t) + _ibNightHtml(t)" in JS
    fn = JS[JS.index("function _ibRefusalBadge(t) {"):][:900]
    assert "просит не писать" in fn and "в реестре" in fn
    assert "if (!t) return ''" in fn
