"""Точечный повтор был только в боте, а в мини-аппе — повтор целиком.

РАЗРЫВ. У операции, упавшей частью целей, в мини-аппе была ОДНА кнопка
повтора, и она ставила операцию заново ЦЕЛИКОМ (`params_for_retry`). У бота
рядом с ней жила вторая, точечная (`operation_bus.submit_retry_failed`), и
её собственный докстринг называет цену разницы: «Перезапуск целиком тратит
лимиты аккаунтов и повторно обрабатывает успешные цели — то есть даёт дубли
постов и повторные вступления».

То есть на ГЛАВНОЙ поверхности продукта владельцу был доступен только
дорогой повтор, а дешёвый и безопасный — в боте. Повторное вступление и
второй пост в ту же группу с того же аккаунта — спам-сигнатура, то есть
риск бана, а не неудобство.

Движок, его проверки (`retry_blocker`), реестр поддерживаемых типов
(`retry_targets_meta`) и отказы текстом существовали всё это время. Не было
двери. Правило, которое держит набор: дверь есть; поддерживаемость типа
приходит С СЕРВЕРА (кнопка, отвечающая «не поддержано», — тупик с тапом);
причина отказа движка доходит до экрана как есть.
"""
from __future__ import annotations

import os
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]

import sys  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from miniapp_source import api_function, api_routes, miniapp_source  # noqa: E402

HTML = miniapp_source()
BOT = (ROOT / "bot" / "handlers" / "mass_ops.py").read_text(encoding="utf-8")
BUS = (ROOT / "services" / "operation_bus.py").read_text(encoding="utf-8")


def test_the_door_exists():
    assert "/api/miniapp/operation/{op_id}/retry_targets" in api_routes(), (
        "точечного повтора в мини-аппе снова нет — остался только повтор "
        "целиком, который даёт дубли постов и повторные вступления")


def test_the_door_calls_the_engine_and_not_its_own_copy():
    body = api_function("retry_operation_targets")
    assert body, "хендлер точечного повтора не найден"
    assert "submit_retry_failed" in body, (
        "дверь не зовёт движок — вторая реализация повтора означает вторую "
        "правду о том, какие цели брать")
    # Скоуп держит движок: он сверяет owner_id исходной операции.
    assert "uid, op_id" in body, "владелец не передан движку"
    assert "owner_id" in BUS[BUS.index("async def submit_retry_failed("):][:1200], (
        "движок перестал сверять владельца, а дверь на это полагается")


def test_the_engine_refusal_reaches_the_screen():
    """«Повторять нечего» и «тип не поддержан» — разные ответы."""
    body = api_function("retry_operation_targets")
    assert 'res.get("reason")' in body, (
        "причина отказа подменена общим текстом — человек пойдёт гадать")
    assert "404" in body and "409" in body, (
        "чужая операция и осознанный отказ отвечают одним кодом: экран не "
        "сможет их различить")


def test_the_screen_learns_support_from_the_server():
    lst = api_function("operations")
    assert "supports_retry_failed" in lst, (
        "список не говорит, поддержан ли точечный повтор — экран начнёт "
        "угадывать по типу операции своим списком")
    assert "retry_targets_ok" in HTML, "экран не читает флаг поддержки"
    assert "o.retry_targets_ok" in HTML[HTML.index("function opCanRetryTargets"):][:300], (
        "кнопка показывается без оглядки на поддержку типа")


def test_the_button_is_hidden_when_nothing_failed():
    i = HTML.index("function opCanRetryTargets")
    body = HTML[i:i + 300]
    assert "err_cnt" in body, (
        "кнопка «только упавшие» горит там, где не упало ни одной цели")
    assert "opCanRetry(o)" in body, (
        "кнопка игнорирует общие запреты повтора (идущая операция, "
        "операция на ревью)")


def test_both_retries_stay_and_the_safe_one_is_first():
    """Повтор целиком не удаляем: он нужен, когда цели не добраны вовсе."""
    i = HTML.index("Только упавшие")
    j = HTML.index("↺ Целиком")
    assert i < j, (
        "дорогой повтор стоит раньше безопасного — по умолчанию выберут его")
    assert "retryOp(" in HTML, "повтор целиком исчез"


def test_the_confirmation_says_what_it_will_not_do():
    i = HTML.index("async function retryOpTargets")
    body = HTML[i:i + 900]
    assert "askConfirm" in body, "повтор ставится без подтверждения"
    assert "Успешные цели заново не берутся" in body, (
        "подтверждение не объясняет, чем этот повтор отличается от повтора "
        "целиком, — а именно в этом вся его суть")
    assert "plural(" in body, "число целей без склонения — «3 цель»"


def test_the_bot_still_has_its_own_button():
    """Дверь в мини-аппе не должна забрать кнопку у бота."""
    assert 'F.action == "retry_targets"' in BOT, (
        "у бота пропала точечная кнопка — это не перенос, а потеря")
    assert "submit_retry_failed" in BOT, "бот перестал звать движок"
