"""Витрина для ИИ-помощников клиентов отчитывается владельцу.

РАЗРЫВ. Точка включала посредника сделок (`agent_deals_enabled`) и не узнавала
о нём НИЧЕГО. Каждое обращение агента ложится в agent_deal_offers со своим
исходом (запечатано, сделка сошлась, максимум оказался ниже, человек
подтвердил), а экран «Сделки на автопилоте» не показывал ни одного числа: ни
сколько агентов приходило, ни сколько сделок сошлось, ни сколько людей дошло до
бота. Решение у владельца есть — поднять или опустить свой минимум, — но судить
было не по чему.

Замыслы 7, 9 и 14 docs/INTENT.md.
"""
from __future__ import annotations

import inspect
from pathlib import Path

from services import deal_mediator as dm
from tests.miniapp_source import api_function, js_function

ROOT = Path(__file__).resolve().parents[1]


def test_vyborka_tolko_svoikh_i_za_okno():
    sql = dm._REPORT_SQL
    assert "owner_id = $1" in sql, "чужие обращения нас не касаются"
    assert "make_interval(days => $2)" in sql
    assert "GROUP BY status, currency" in sql, (
        "суммы разных валют складывать нельзя — группируем и по валюте")


def test_summy_skladyvayutsya_po_valyutam():
    src = inspect.getsource(dm.owner_report)
    assert 'earned[cur] = earned.get(cur, 0)' in src
    assert '"currency": cur' in src, "сумма без валюты владельцу ничего не говорит"


def test_dengi_schitayutsya_tolko_po_podtverzhdennym():
    src = inspect.getsource(dm.owner_report)
    assert 'if st == "claimed":' in src, (
        "деньгами можно называть только то, что человек подтвердил")


def test_iskhody_po_russki():
    assert set(dm.STATUS_RU) >= {"sealed", "matched", "missed", "claimed"}
    assert all(not v.isascii() for v in dm.STATUS_RU.values())
    assert dm.STATUS_RU["missed"] == (
        "максимум агента оказался ниже запечатанной цены")


def test_kody_sovpadayut_s_temi_chto_pishet_posrednik():
    """Исход «не сошлось» посредник пишет как 'missed'.

    Словарь на выдуманном коде («no_deal») показывал бы владельцу ноль при
    любом числе несошедшихся сделок.
    """
    src = inspect.getsource(dm.bid)
    assert "'missed'" in src and "'matched'" in src
    for code in ("matched", "missed", "sealed", "claimed"):
        assert code in dm.STATUS_RU


def test_pustota_ne_vydaetsya_za_rabotu():
    assert dm.report_words({"asks": 0}) == "агенты не приходили"


def test_stroka_nazyvaet_sdelki_i_podtverzhdeniya():
    words = dm.report_words({"asks": 10, "callers": 3, "matched": 2,
                             "claimed": 1, "missed": 4})
    assert words == ("обращений 10; агентов 3; сделок 3; не сошлось 4; "
                     "подтверждено людьми 1")


def test_dengi_s_valyutoi():
    assert dm._money(12345, "USD") == "123.45 USD"
    assert dm._money(0, "") == "0.00"


def test_okno_ogranicheno_i_v_sluzhbe_i_v_ruchke():
    assert "min(int(days or 30), 365)" in inspect.getsource(dm.owner_report)
    fn = api_function("agent_deals_report")
    assert "Окно — от 1 до 365 дней" in fn and "Неверное число дней" in fn
    assert "Unauthorized" in fn
    assert "Не удалось прочитать отчёт по сделкам с агентами." in fn


def test_marshrut_zaregistrirovan():
    snap = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text("utf-8")
    assert "/api/miniapp/sales/agent-deals" in snap


def test_ekran_zovet_otchet_i_chesten_v_pustote():
    fn = js_function("loadAgentDeals")
    assert "Сделки с ИИ-помощниками" in fn
    assert "Это не «витрина не работает»" in fn, (
        "пустой отчёт обязан объяснить, что он значит")
    assert "по прайсу" in fn, (
        "рядом с подтверждённой суммой нужен прайс тех же сделок: иначе не "
        "видно, сколько витрина уступила")
    scr = (ROOT / "mini_app" / "screens" / "sales_autopilot.js").read_text("utf-8")
    assert "loadAgentDeals(Number(window._AD_DAYS) || 30);" in scr, (
        "раздел, который никто не зовёт, владелец не увидит")
    assert "id=\"apAgentDeals\"" in scr, "разделу нужно место на экране"
