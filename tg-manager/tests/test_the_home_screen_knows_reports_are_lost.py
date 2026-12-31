"""Главный экран говорит, что отчёты не дошли.

РАЗРЫВ. Задержанные отчёты стали видны в ленте уведомлений, но на главном
экране — «что требует внимания» — их не было. Владелец, не получивший отчёт об
операции, принимает решения вслепую и даже не знает, что отчёт был.

Карточка НАМЕРЕННО без кнопки действия, кроме перехода: «отправить сейчас» из
мини-аппа упёрлось бы в тот же Telegram, который и не принимает, то есть
кнопка обещала бы власть, которой нет (замысел 8).

Замыслы 6, 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from services import mini_app_dashboard as md

ROOT = Path(__file__).resolve().parents[1]
_UID = 990_997_981


class _Pool:
    """Пул, у которого всё пусто, кроме очереди отчётов."""

    def __init__(self, waiting: int, oldest_age_s: int):
        self._w, self._age = waiting, oldest_age_s

    async def fetch(self, sql, *a):
        return []

    async def fetchrow(self, sql, *a):
        return None

    async def fetchval(self, sql, *a):
        return 0


def _card(waiting: int, hours: int, monkeypatch):
    from services import notify_outbox as nb

    async def fake(pool, user_id):
        d = {"waiting": waiting, "oldest_age_s": hours * 3600,
             "give_up_hours": 24, "next_attempt_at": None, "attempts": 1,
             "rows": []}
        d["words"] = nb.waiting_words(d)
        return d

    monkeypatch.setattr(nb, "waiting_for", fake)
    loop = asyncio.new_event_loop()
    try:
        res = loop.run_until_complete(md.attention_items(_Pool(waiting, hours * 3600), _UID))
    finally:
        loop.close()
    return next((i for i in res["items"] if i["kind"] == "reports_undelivered"), None)


def test_dolgoe_molchanie_eto_krasnaya_kartochka(monkeypatch):
    card = _card(4, 8, monkeypatch)
    assert card is not None, "восемь часов без отчёта — это не «всё в порядке»"
    assert card["severity"] == "high"
    assert "Отчётов не дошло: 4" in card["title"]
    assert card["count"] == 4


def test_para_chasov_eto_oranzhevaya_kartochka(monkeypatch):
    card = _card(1, 2, monkeypatch)
    assert card is not None and card["severity"] == "medium", card


def test_minutnaya_zaderzhka_na_glavnyi_ekran_ne_lezet(monkeypatch):
    """Очередь повторяет отправку минутами — это нормальная работа, а не
    беда. Поднимать её на главный экран значит приучать не смотреть туда."""
    assert _card(2, 0, monkeypatch) is None


def test_pustaya_ochered_molchit(monkeypatch):
    assert _card(0, 9, monkeypatch) is None


def test_knopka_vedet_v_lentu_a_ne_obeshchaet_otpravku(monkeypatch):
    card = _card(3, 7, monkeypatch)
    assert card["action"] == {"label": "🔔 Открыть уведомления",
                              "screen": "notifications"}
    js = (ROOT / "mini_app" / "screens" / "dashboard.js").read_text("utf-8")
    assert "notifications: () => (typeof openNotificationsFeed === 'function')" in js, (
        "экран карточки обязан быть известен фронту, иначе кнопка немая")


def test_sboi_chteniya_ocheredi_ne_ronyaet_ekran(monkeypatch):
    from services import notify_outbox as nb

    async def boom(pool, user_id):
        raise RuntimeError("нет связи")

    monkeypatch.setattr(nb, "waiting_for", boom)
    loop = asyncio.new_event_loop()
    try:
        res = loop.run_until_complete(md.attention_items(_Pool(0, 0), _UID))
    finally:
        loop.close()
    assert "items" in res, "один упавший блок не должен уносить весь экран"
