"""Перед запуском видно тех, кто уже просил больше не писать.

Реестр отказов наполняет тап оператора, а просьба приходит словами в
переписку. Пока её не отметили, рассылка идёт человеку снова — и узнаёт об
этом владелец из жалобы, а не из предпросмотра.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from services import refusal_words as rw

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "mini_app" / "screens" / "app_campaigns.js").read_text("utf-8")
DA = (ROOT / "services" / "dm_audience.py").read_text("utf-8")


class _Pool:
    """Переписка: один просил не писать, второй спрашивал цену."""

    def __init__(self, rows=None, fail=False):
        self.rows = rows if rows is not None else [
            {"peer_user_id": 501, "text_enc": "больше не пишите"},
            {"peer_user_id": 502, "text_enc": "а сколько стоит?"},
        ]
        self.fail = fail
        self.asked = []

    async def fetch(self, sql, *args):
        if self.fail:
            raise RuntimeError("база молчит")
        self.asked.append(args)
        return self.rows


def _run(coro):
    return asyncio.run(coro)


def test_находит_только_просивших(monkeypatch):
    # В базе текст зашифрован; расшифровку подменяем, проверяем мерку.
    monkeypatch.setattr("services.unified_inbox._decrypt", lambda x: x or "")
    got = _run(rw.among_peers(_Pool(), 7, [501, 502]))
    assert got == {"ids": [501], "scanned": 2, "whole": True}, got


def test_сбой_базы_не_выдают_за_никто_не_просил():
    assert _run(rw.among_peers(_Pool(fail=True), 7, [1])) is None, (
        "«никто не просил» — это обещание, непрочитанную базу за него не выдают")
    assert "не удалось" in rw.warning(None)


def test_пустая_аудитория_в_базу_не_ходит():
    class _Boom:
        async def fetch(self, *_a):
            raise AssertionError("лишний запрос в базу")
    assert _run(rw.among_peers(_Boom(), 7, [])) == {"ids": [], "scanned": 0,
                                                    "whole": True}
    assert _run(rw.among_peers(_Boom(), 7, ["не число", 0, -5]))["ids"] == []


def test_про_осмотренных_не_целиком_говорят_вслух(monkeypatch):
    monkeypatch.setattr("services.unified_inbox._decrypt", lambda x: x or "")
    pool = _Pool()
    got = _run(rw.among_peers(pool, 7, list(range(1, rw.MAX_SCAN + 50))))
    assert got["whole"] is False and got["scanned"] == rw.MAX_SCAN
    assert len(pool.asked[0][1]) == rw.MAX_SCAN, "в запрос уходит только потолок"
    said = rw.warning({"ids": [1, 2], "scanned": rw.MAX_SCAN, "whole": False})
    assert str(rw.MAX_SCAN) in said and "остальных" in said


def test_предупреждение_не_запрещает_запуск_а_называет_число():
    said = rw.warning({"ids": [1, 2, 3], "scanned": 10, "whole": True})
    assert said.startswith("Похоже, 3 из получателей")
    assert "реестре отказов их нет" in said and "пойдёт" in said
    assert rw.warning({"ids": [], "scanned": 10, "whole": True}) == "", (
        "таких нет — и строки нет"
    )


def test_предпросмотр_читает_мерку_и_переживает_её_сбой():
    assert "_rw.among_peers(" in DA
    assert '"asked_stop_note": _rw_warning(asked_stop),' in DA
    body = DA[DA.index("asked_stop = None"):][:700]
    assert "log.warning" in body, "сбой мерки не отменяет предпросмотр"
    assert "_coo.add" not in body, "в реестр вносит тап оператора"
    # Реестр считается отдельной строкой и до этой проверки: двойного счёта нет.
    assert DA.index("opted_out = 0") < DA.index("asked_stop = None")


def test_строка_стоит_в_подтверждении_запуска():
    fn = JS[JS.index("async function _dmAudienceNote(id)"):][:1600]
    assert "d.asked_stop_note" in fn and "⚠️" in fn
    assert "askConfirm(msg + await _dmAudienceNote(id))" in JS, (
        "предупреждение читают ДО запуска, а не в отчёте")
