"""Объявление в группы говорит правду о темпе.

РАЗРЫВ. Исполнитель держит суточный потолок объявлений на аккаунт
(GROUP_ANNOUNCE_DAILY_CAP = 30, владельцем — до 80) и продолжает назавтра с
того же места, а мини-апп обещал все группы сразу: подтверждение называло
«групп: 100», тост говорил «Объявление запущено · групп: 100». Сегодня уходило
тридцать, и владелец считал, что сотня уже в работе. Ни темпа (пауза 25–60 с
между группами), ни остатка на завтра, ни потолка владелец не видел нигде, и
задать свой потолок из мини-аппа было нельзя — только из бота.

Замыслы 2, 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

from services.op_drivers import broadcast as bc
from tests.miniapp_source import api_function, js_function

ROOT = Path(__file__).resolve().parents[1]


def test_plan_delit_gruppy_na_segodnya_i_ostatok():
    p = bc.announce_plan(100, 30, 0)
    assert p["today"] == 30 and p["rest"] == 70
    assert p["days"] == 1 + 3, "70 остатка при потолке 30 — это ещё трое суток"


def test_uzhe_otpravlennoe_segodnya_vychitaetsya():
    p = bc.announce_plan(10, 30, 28)
    assert p["today"] == 2 and p["rest"] == 8


def test_ischerpannyi_potolok_nazvan_pryamo():
    p = bc.announce_plan(10, 30, 30)
    assert p["today"] == 0
    words = bc.announce_plan_words(p)
    assert "потолок суток исчерпан" in words and "завтра" in words


def test_pustoi_spisok_ne_obeshchaet_otpravku():
    assert bc.announce_plan_words(bc.announce_plan(0, 30, 0)) == (
        "групп нет — отправлять некуда")


def test_slova_nazyvayut_i_temp_i_ostatok():
    words = bc.announce_plan_words(bc.announce_plan(100, 30, 0))
    assert "сегодня уйдёт в 30 из 100" in words
    assert "остальные 70" in words and "4 дн." in words
    assert "пауза 25–60 с" in words, "темп владелец обязан видеть до запуска"


def test_vremya_schitaetsya_po_nastoyashchei_pauze():
    """Оценка берётся из той же паузы, с которой шлёт исполнитель."""
    p = bc.announce_plan(30, 30, 0)
    lo, hi = bc._w.GROUP_ANNOUNCE_GAP_S
    assert p["gap_s"] == [int(lo), int(hi)]
    assert p["minutes_today"] == round(30 * ((lo + hi) / 2) / 60)


def test_potolok_vladeltsa_ne_vyshe_servernogo():
    assert bc.group_announce_cap(10_000) == bc._w.GROUP_ANNOUNCE_DAILY_CAP_MAX
    assert bc.group_announce_cap(0) == bc._w.GROUP_ANNOUNCE_DAILY_CAP


def test_predprosmotr_nichego_ne_otpravlyaet():
    fn = api_function("groups_announce_preview")
    assert "operation_bus" not in fn and "submit(" not in fn, (
        "предпросмотр обязан быть только чтением")
    assert "Аккаунт не найден" in fn
    assert "announce_plan(" in fn and "announce_plan_words(" in fn
    assert "Не удалось прочитать, сколько объявлений уже ушло" in fn, (
        "без счёта за сутки врать «потолок свободен» нельзя")


def test_otpravka_peredaet_potolok_ispolnitelyu():
    fn = api_function("groups_announce")
    assert '"per_day": cap' in fn, (
        "потолок, показанный владельцу, обязан дойти до исполнителя")
    assert "announce_plan(" in fn, "ответ обязан нести тот же план"


def test_ekran_sprashivaet_plan_do_podtverzhdeniya():
    fn = js_function("submitGroupAnnounce")
    assert "/api/miniapp/groups/announce/preview" in fn
    i = fn.index("/api/miniapp/groups/announce/preview")
    j = fn.index("askConfirm")
    assert i < j, "план обязан быть посчитан ДО подтверждения"
    assert "plan.words" in fn, "подтверждение обязано называть настоящий темп"
    assert "Объявление поставлено" in fn, (
        "«запущено · групп: 100» обещало сотню сегодня")


def test_potolok_sprashivayut_kogda_on_reshaet_delo():
    fn = js_function("_gaAskPerDay")
    assert "plan.rest" in fn, (
        "когда всё уходит сегодня, лишний вопрос владельцу не нужен")
    assert "выше риск флуда и бана" in fn


def test_marshrut_zaregistrirovan():
    snap = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text("utf-8")
    assert "/api/miniapp/groups/announce/preview" in snap
