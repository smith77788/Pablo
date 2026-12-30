"""Инвайт тоже предупреждает про тех, кто просил больше не писать.

Инвайт — самая баноопасная операция продукта. Приглашение человеку, который
прямо просил его не трогать, кончается жалобой и баном аккаунта. Реестр таких
не отсекает: туда вносит тап оператора, а просьба осталась словами.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from services import invite_preflight as ip
from services import refusal_words as rw

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "mini_app" / "screens" / "invite.js").read_text("utf-8")
SRC = (ROOT / "services" / "invite_preflight.py").read_text("utf-8")


class _Pool:
    def __init__(self, ids=(501, 502), refusals=((501, "больше не пишите"),), fail=False):
        self.ids, self.refusals, self.fail = ids, refusals, fail
        self.queries = []

    async def fetch(self, sql, *args):
        self.queries.append(sql)
        if self.fail:
            raise RuntimeError("база молчит")
        if "DISTINCT k FROM" in sql:
            return [{"k": i} for i in self.ids]
        return [{"peer_user_id": p, "text_enc": t} for p, t in self.refusals]


def _run(coro):
    return asyncio.run(coro)


def test_числовые_id_берутся_из_того_же_источника():
    # Ключ аудитории предпочитает @username, по нему переписку не найти.
    assert ip._ID_SQL.keys() == ip._KEY_SQL.keys()
    assert "src_t.format(expr=_ID_SQL[source])" in SRC, (
        "оба запроса собираются из одной заготовки: отбору негде разойтись")
    assert ip._ID_SQL["bot_users"] == "bu.user_id"


def test_находит_просивших_среди_аудитории(monkeypatch):
    monkeypatch.setattr("services.unified_inbox._decrypt", lambda x: x or "")
    pool = _Pool()
    got = _run(ip._asked_stop(pool, 7, "SELECT user_id AS k FROM t", [7]))
    assert got["asked_stop"] == 1
    assert "Приглашение к ним пойдёт" in got["asked_stop_note"], (
        "в инвайте речь про приглашение, а не про рассылку")
    assert f"LIMIT {rw.MAX_SCAN + 1}" in pool.queries[0], (
        "на один больше потолка — чтобы знать, что список осмотрен не целиком")


def test_сбой_чтения_id_не_обещает_что_таких_нет():
    got = _run(ip._asked_stop(_Pool(fail=True), 7, "SELECT 1 AS k", [7]))
    assert got == {}, "пустой словарь: экран ничего не обещает"


def test_сбой_самой_мерки_говорит_вслух(monkeypatch):
    async def _none(pool, owner_id, ids):
        return None
    monkeypatch.setattr(rw, "among_peers", _none)
    got = _run(ip._asked_stop(_Pool(), 7, "SELECT 1 AS k", [7]))
    assert got["asked_stop"] == 0
    assert "не удалось" in got["asked_stop_note"], (
        "молчание читалось бы как «таких нет»")


def test_экран_показывает_строку_рядом_с_разбором_аудитории():
    assert "b.asked_stop_note" in JS
    i = JS.index("b.asked_stop_note")
    around = JS[i - 400:i + 300]
    assert "esc(b.asked_stop_note)" in around, "текст с сервера экранируется"
    assert "⚠️" in around
    # Кнопка запуска остаётся на месте: это предупреждение, а не блокировка.
    assert "disabled" not in around
