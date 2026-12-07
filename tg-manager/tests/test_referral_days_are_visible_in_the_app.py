"""Начисления ДНЯМИ подписки видны в мини-аппе, а не только во всплывашке.

НАХОДКА (07.12.2026). У реферальной программы две разные награды, и экран
показывал одну. Денежную комиссию амбассадора (`ambassador_status`,
`commission_ledger`) экран печатал как «Заработано $N». А вторая —
`referral_commissions`: доля от оплаченного срока приглашённого ДНЯМИ
подписки, с КАЖДОЙ его оплаты (`services/referral_commission.py`). Её владелец
видел ровно один раз — в уведомлении «+N дн. подписки» сразу после оплаты, —
и больше нигде: итог читала одна функция (`totals`), и её звал только бот
(`/referral`). То есть в приложении программа выглядела вдвое беднее, чем есть.

Итог берётся той же дверью, что печатает бот: второй счётчик по той же
таблице рано или поздно скажет другое число.
"""
from __future__ import annotations

import os
import re

from tests.miniapp_source import api_source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HTML = open(os.path.join(ROOT, "mini_app", "index.html"), encoding="utf-8").read()
API = api_source()


def _handler(name: str) -> str:
    i = API.index(f"async def {name}(request")
    j = API.index("\n    async def ", i + 10)
    return API[i:j]


def test_the_route_reads_the_shared_door():
    body = _handler("referral_overview_detail")
    assert "referral_commission" in body, "итог днями не читается вовсе"
    assert ".totals(" in body, (
        "итог считается своим запросом — второй счётчик по той же таблице "
        "разойдётся с ботом")
    for key in ('"bonus_days"', '"bonus_count"', '"bonus_pct"'):
        assert key in body, key


def test_the_screen_shows_the_days():
    i = HTML.index("async function openReferral(")
    j = HTML.index("\nasync function ", i + 10)
    fn = HTML[i:j]
    assert "bonus_days" in fn, "экран не печатает начисленные дни"
    assert "referralBonus" in fn


def test_the_markup_has_a_place_for_it():
    assert 'id="referralBonus"' in HTML
    assert HTML.count('id="referralBonus"') == 1, (
        "дубль идентификатора разметки: txt() запишет в первый попавшийся")


def test_the_empty_case_explains_itself_in_russian():
    """Нулевые дни — это объяснение, а не пустое место."""
    i = HTML.index("async function openReferral(")
    j = HTML.index("\nasync function ", i + 10)
    fn = HTML[i:j]
    assert "Пока ни одного начисления днями" in fn
    assert not re.search(r"[A-Za-z]{4,}\s*(?:начисл|дней)", fn), (
        "английские слова в подписи владельцу")
