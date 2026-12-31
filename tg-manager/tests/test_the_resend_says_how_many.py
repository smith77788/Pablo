"""Повтор недоставленным называет число ДО подтверждения.

РАЗРЫВ. Кнопка «Отправить недоставленным» спрашивала «Отправить рассылку
повторно только тем, кто её НЕ получил?» — и ставила операцию. Скольким
уйдёт, владелец узнавал из тоста ПОСЛЕ запуска, а отказы (журнал доставки
вычищен по сроку хранения, бот удалён, все активные подписчики уже
получили) — только после нажатия. Теперь число считает та же дверь, что и
сама отправка, поэтому подтверждение и работа не могут разойтись.

Замыслы 2, 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

import inspect
from pathlib import Path

from services import broadcaster
from tests.miniapp_source import api_function, js_function

ROOT = Path(__file__).resolve().parents[1]


def test_otbor_zhivet_v_odnom_meste():
    """Предпросмотр и отправка берут получателей из одной двери."""
    assert inspect.iscoroutinefunction(broadcaster.undelivered_selection)
    for name in ("undelivered_preview", "resend_undelivered"):
        src = inspect.getsource(getattr(broadcaster, name))
        assert "await undelivered_selection(pool, owner_id, bc_id)" in src, name
    send = inspect.getsource(broadcaster.resend_undelivered)
    assert "broadcast_delivery_log" not in send, (
        "второй список условий — это второе, другое число")


def test_otkazy_ostalis_v_otbore_a_ne_pereekhali_v_otpravku():
    src = inspect.getsource(broadcaster.undelivered_selection)
    for mark in ("delivery_log_pruned", "Бот не найден",
                 "У исходной рассылки нет текста",
                 "Все активные подписчики уже получили рассылку"):
        assert mark in src, mark
    assert "Журнал доставки этой рассылки уже удалён" in src, (
        "без журнала повтор ушёл бы ВСЕМ — это должно отказывать и в "
        "предпросмотре тоже")


def test_predprosmotr_nichego_ne_stavit():
    src = inspect.getsource(broadcaster.undelivered_preview)
    assert "operation_bus" not in src and "INSERT" not in src
    assert '"total_users": total' in src


def test_slova_schitayut_po_russki():
    assert broadcaster._recipients_word(1) == "получателю"
    assert broadcaster._recipients_word(11) == "получателям"
    assert broadcaster._recipients_word(21) == "получателю"
    assert broadcaster._recipients_word(5) == "получателям"


def test_ruchka_tolko_chitaet_i_proveryaet_vkhod():
    fn = api_function("broadcast_resend_preview")
    assert "Unauthorized" in fn and "Неверный идентификатор рассылки" in fn
    assert "undelivered_preview" in fn and "resend_undelivered" not in fn
    snap = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text("utf-8")
    assert "/api/miniapp/broadcast/{bc_id}/resend/preview" in snap


def test_ekran_sprashivaet_posle_podscheta():
    fn = js_function("resendBcast")
    i_prev = fn.index("/resend/preview")
    i_ask = fn.index("askConfirm")
    i_post = fn.index("method:'POST'")
    assert i_prev < i_ask < i_post, "сперва число, потом вопрос, потом работа"
    assert "plan.words" in fn, "в вопросе должно стоять само число"
    assert "Не удалось посчитать недоставленных" in fn, (
        "сбой подсчёта нельзя выдавать за согласие владельца")
