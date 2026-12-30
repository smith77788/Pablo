"""Просьбу «больше не пишите» замечают, а не ждут, что её прочтут.

Реестр отказов фильтрует все будущие рассылки, но наполняется явным тапом, а
сама просьба приходит текстом в ЛС, в очереди из сотен разговоров. Пропущенная
просьба — жалоба на спам, бан аккаунта флота и потерянный человек.
"""
from __future__ import annotations

from pathlib import Path

from services import refusal_words as rw

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "mini_app" / "screens" / "crm_inbox.js").read_text("utf-8")
UI = (ROOT / "services" / "unified_inbox.py").read_text("utf-8")


def test_явную_просьбу_узнают_в_любом_виде():
    for said in ("стоп", "СТОП!!!", "Стоп.", "отписаться", "Отпишите",
                 "не пишите мне больше", "Больше не пишите, пожалуйста",
                 "прекратите писать мне", "удалите мой номер",
                 "не присылайте мне больше ничего", "unsubscribe", "STOP"):
        assert rw.looks_like_refusal(said), said


def test_сомнительное_отказом_не_зовут():
    # Ложная метка обвиняет продукт в спаме, а «не интересует» — это возражение
    # в продаже, и снимать такого человека с рассылок нельзя.
    for said in ("стоп, а сколько стоит?", "не интересует", "дорого",
                 "подумаю", "а что если не писать вам?", "Стоп-кран сломался",
                 "напишите мне завтра", "", None, "спамят все подряд, кстати"):
        assert not rw.looks_like_refusal(said), said


def test_короткое_слово_считается_только_целым_сообщением():
    assert rw.looks_like_refusal("стоп")
    assert not rw.looks_like_refusal("стоп машина, это интересно")
    # А прямая фраза — в тексте любой длины.
    assert rw.looks_like_refusal(
        "Спасибо за предложение, но больше не пишите мне, пожалуйста.")


def test_в_ленте_берут_последнюю_входящую_просьбу():
    msgs = [
        {"direction": "in", "text": "не пишите мне больше", "at": "1"},
        {"direction": "out", "text": "стоп", "at": "2"},          # наша реплика
        {"direction": "in", "text": "Больше не пишите", "at": "3"},
        {"direction": "in", "text": "а сколько стоит?", "at": "4"},
    ]
    got = rw.found_in(msgs)
    assert got and got["at"] == "3", got
    assert rw.found_in([{"direction": "in", "text": "привет"}]) is None
    assert rw.found_in([]) is None
    assert rw.found_in(None) is None


def test_объяснение_говорит_чем_это_грозит_и_не_мешает_отвечать():
    said = rw.note({"text": "стоп"}, False)
    assert "реестр" in said and "следующая рассылка" in said
    assert "Отвечать" in said, "отказ от рассылок не запрещает ответить человеку"
    # Уже в реестре — та же находка читается иначе и никого не торопит.
    done = rw.note({"text": "стоп"}, True)
    assert "уже в реестре" in done and "следующая рассылка" not in done
    assert rw.note(None, False) == ""


def test_переписка_приносит_находку_но_в_реестр_не_пишет():
    assert "from services import refusal_words as _rw" in UI
    assert "_rw.found_in(msgs)" in UI
    assert '**({"refusal": refusal} if refusal else {}),' in UI, (
        "ключа нет вовсе, когда просьбы не нашли")
    body = UI[UI.index("refusal = None"):][:900]
    assert "_coo.add" not in body and "INSERT" not in body, (
        "в реестр вносит тап оператора, а не мерка")
    assert "log.warning" in body, "сбой мерки не роняет переписку"


def test_экран_ставит_просьбу_перед_кнопкой_реестра():
    assert "_ibRefusalHtml(d.refusal, d.opted_out) + _ibOptOutHtml(" in JS, (
        "предупреждение стоит ПЕРЕД кнопкой, иначе тап и чтение в разных местах")
    fn = JS[JS.index("function _ibRefusalHtml("):][:900]
    assert "esc(r.note)" in fn and "esc(quote)" in fn, "и фраза, и объяснение экранируются"
    assert "if (!r || !r.note) return ''" in fn, "нет находки — нет блока"
