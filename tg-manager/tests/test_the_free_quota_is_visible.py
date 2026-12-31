"""Остаток бесплатных операций месяца виден владельцу.

РАЗРЫВ. На бесплатном тарифе владельцу даётся QUOTA_FREE_OPS_MONTH
операций в календарный месяц, но узнать остаток было негде: квота
показывалась ТОЛЬКО как отказ «бесплатные N операций в этом месяце
исчерпаны» — уже после тапа по работе. Функция `free_quota.remaining`
написана с пометкой «для экрана тарифа», и ни один экран её не звал.

Замыслы 4, 8 и 9 docs/INTENT.md.
"""
from __future__ import annotations

import datetime as dt

from services import free_quota as q
from tests.miniapp_source import api_function, js_function


def test_schetchik_obnulyaetsya_pervogo_chisla():
    assert q.next_reset(dt.datetime(2026, 12, 31, tzinfo=dt.timezone.utc)) == (
        dt.date(2027, 1, 1)), "декабрь обязан переводить год"
    assert q.next_reset(dt.datetime(2026, 1, 5, tzinfo=dt.timezone.utc)) == (
        dt.date(2026, 2, 1))


def test_slova_nazyvayut_ostatok_i_datu():
    now = dt.datetime(2026, 12, 31, tzinfo=dt.timezone.utc)
    words = q.words(7, now)
    assert words.startswith("осталось 7 из ")
    assert "обнулится 1 января" in words
    assert "прогрев аккаунтов в квоту не входит" in words, (
        "исключение из квоты (EXCLUDED_OPS) владелец должен видеть")


def test_ischerpannaya_kvota_nazvana_ischerpannoi():
    words = q.words(0, dt.datetime(2026, 5, 2, tzinfo=dt.timezone.utc))
    assert "исчерпаны" in words and "обнулится 1 июня" in words
    assert "осталось" not in words


def test_vyklyuchennaya_kvota_ne_obeshchaet_operatsii(monkeypatch):
    monkeypatch.setenv("QUOTA_FREE_OPS_MONTH", "0")
    assert q.words(5) == "бесплатных операций нет — нужен платный тариф"


def test_ruchka_otdaet_kvotu_tolko_besplatnomu():
    fn = api_function("subscription")
    assert 'if plan == "free":' in fn, (
        "платному тарифу месячная квота не нужна и запрос к базе тоже")
    assert "_fq.remaining(pool, uid)" in fn and "_fq.words(_left)" in fn
    assert "free_ops: dict = {}" in fn and "**free_ops" in fn, (
        "сбой подсчёта означает отсутствие полей, а не выдуманный остаток")


def test_ekran_molchit_kogda_chisla_net():
    fn = js_function("_billingQuota")
    assert "sub && sub.free_ops_words" in fn
    assert "box.textContent = words ? ('Квота: ' + words) : ''" in fn, (
        "без числа с сервера строки быть не должно")
    assert "Number(sub.free_ops_left) === 0" in fn, (
        "исчерпанная квота выделяется цветом")
    assert "createElement('div')" in fn, "узел создаётся из JS"
    assert "_billingQuota(sub)" in js_function("openBilling")
