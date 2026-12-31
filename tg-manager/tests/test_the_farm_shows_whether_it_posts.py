"""Видно, как идёт наполнение ресурсов фермы, а не только их возраст.

РАЗРЫВ. Ферма наполняет ресурсы по расписанию, и каждый слот пишется в
`farm_post_log` с исходом: ok=TRUE — пост ушёл, ok=FALSE с причиной — не ушёл,
NULL — слот занят и ещё не решён. Этот журнал не читал ни один маршрут
мини-аппа: экран показывал, что ресурсы «отлёживаются» и «срок выдержан», а
постов в них могло не быть вовсе. Пустой ресурс Telegram считает свежим — тогда
вся отлёжка впустую, и узнать об этом было неоткуда.

Замыслы 1, 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

import inspect
from pathlib import Path

from services import resource_farm as rf
from tests.miniapp_source import api_function, js_function

ROOT = Path(__file__).resolve().parents[1]


def test_ischody_slotov_razlichayutsya():
    """ok IS TRUE / IS FALSE / IS NULL — три разных ответа, а не два."""
    src = inspect.getsource(rf.posting_health)
    assert "ok IS TRUE" in src and "ok IS FALSE" in src and "ok IS NULL" in src
    assert "owner_id=$1" in src, "чужой журнал нас не касается"
    assert "make_interval(days => $2)" in src


def test_molchashchie_resursy_schitayutsya_po_vedomym_statusam():
    src = inspect.getsource(rf.posting_health)
    assert "r.status = ANY($2::text[])" in src
    assert "list(TENDED_STATUSES)" in src, (
        "статусы ведения берутся из одного места, а не переписываются руками")
    assert "NOT EXISTS" in src, (
        "ресурс без единого УСПЕШНОГО поста — это и есть «выглядит выдержанным»")


def test_prichiny_otkaza_po_russki():
    assert rf.post_error_words("FLOOD_WAIT 300") == "Telegram попросил подождать"
    assert rf.post_error_words("CHAT_WRITE_FORBIDDEN") == (
        "аккаунту запрещено писать в этот ресурс")
    # Незнакомую причину не прячем и не выдаём за понятную.
    assert rf.post_error_words("СТРАННЫЙ СБОЙ") == "СТРАННЫЙ СБОЙ"
    assert rf.post_error_words("") == "причина не записана"
    assert all(not v.isascii() for v in rf.POST_ERROR_RU.values())


def test_tishina_nazvana_tishinoi_a_ne_poryadkom():
    words = rf.posting_words({"posted": 0, "failed": 0, "waiting": 0})
    assert "ферма не публиковала ничего" in words
    assert "Telegram считает пустой ресурс свежим" in words


def test_slova_nazyvayut_otkazy_i_molchashchie_resursy():
    words = rf.posting_words({"posted": 12, "failed": 3, "waiting": 2,
                              "silent_resources": 5})
    assert words == ("ушло постов 12; не ушло 3; занятых слотов без исхода 2; "
                     "ресурсов без единого поста 5")


def test_okno_i_spisok_ogranicheny():
    src = inspect.getsource(rf.posting_health)
    assert "min(int(days or 7), 365)" in src and "min(int(limit or 20), 100)" in src
    assert '"failed_total"' in src, "обрезанный список отказов обязан назвать итог"


def test_ruchka_proveryaet_okno_i_tolko_chitaet():
    fn = api_function("farm_posting")
    assert "Unauthorized" in fn and "Окно — от 1 до 365 дней" in fn
    assert "Не удалось прочитать журнал наполнения." in fn
    assert "_kick(" not in fn and "operation_bus" not in fn, (
        "это отчёт, а не запуск операции")
    snap = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text("utf-8")
    assert "/api/miniapp/farm/posting" in snap


def test_ekran_pokazyvaet_otkazy_i_chesten_pri_sboe():
    fn = js_function("_farmPostingHtml")
    assert "Как идёт наполнение" in fn
    assert "это не «постов нет»" in fn, (
        "сбой чтения журнала нельзя выдавать за отсутствие постов")
    assert "d.failures" in fn and "failed_total" in fn
    scr = (ROOT / "mini_app" / "screens" / "resource_farm.js").read_text("utf-8")
    assert "id=\"farm-posting\"" in scr, "разделу нужно место на экране"
    assert "_farmPosting(scope,active);" in scr, (
        "раздел, который никто не зовёт, владелец не увидит")
