"""Ответ потоком: клиент видит ответ сразу и как он дописывается.

Изобретение №16 из `docs/INVENTIONS_50.md`. Боль простая и дорогая: кто
ответил первым, тот и продал, а наш менеджер три-восемь секунд молчал, пока
думает модель. Теперь в чате сразу появляется черновик «Думаю…», а готовый
ответ открывается кусками — и только потом уходит настоящим сообщением.

Правила, которые здесь закреплены:
  * черновик НИКОГДА не заменяет сообщение: он живёт у Telegram секунд
    тридцать и исчезает, поэтому sendMessage обязан уйти всегда;
  * «Думаю…» показывается ДО модели — иначе он бессмыслен;
  * анимация идёт внутри прежней паузы «печатает…», а не поверх неё: ответ не
    должен приходить позже, чем приходил;
  * метод молодой — если Telegram его не знает, мы перестаём его звать;
  * без рубильника платформы не уходит ни одного лишнего запроса.
"""
from __future__ import annotations

import asyncio

import pytest

from services import draft_stream as ds


class _Http:
    """Поддельная сессия: запоминает вызовы Bot API."""

    def __init__(self, unknown_method: bool = False):
        self.calls: list[tuple[str, dict]] = []
        self.unknown_method = unknown_method

    def named(self, method: str) -> list[dict]:
        return [p for m, p in self.calls if m == method]


@pytest.fixture(autouse=True)
def _fresh_module(monkeypatch):
    ds._UNSUPPORTED.clear()
    monkeypatch.setattr(ds, "enabled", lambda: True)
    yield
    ds._UNSUPPORTED.clear()


@pytest.fixture
def api(monkeypatch):
    http = _Http()

    async def _call(session, token, method, **params):
        http.calls.append((method, params))
        if http.unknown_method and method == "sendMessageDraft":
            return {"ok": False, "error_code": 404, "description": "Method not found"}
        return {"ok": True}

    from services import bot_api
    monkeypatch.setattr(bot_api, "_call", _call)
    return http


def _run(coro):
    return asyncio.run(coro)


# ── Сам модуль ──────────────────────────────────────────────────────────────

def test_the_steps_grow_and_end_with_the_whole_text():
    parts = ds.steps_of("раз два три четыре пять шесть семь восемь", steps=3)
    assert len(parts) == 3
    assert parts[-1] == "раз два три четыре пять шесть семь восемь", (
        "последний кусок обрезан: клиент увидит ответ на полуслове")
    assert all(parts[i] in parts[i + 1] for i in range(len(parts) - 1)), (
        "куски не нарастают — это не дописывание, а подмена текста")
    assert all(not p.endswith(" ") for p in parts)


def test_a_short_answer_is_shown_at_once():
    assert ds.steps_of("Да, есть", steps=3) == ["Да, есть"], (
        "короткий ответ дробится на части и мельтешит"
    )
    assert ds.steps_of("   ", steps=3) == []


def test_the_draft_id_is_never_zero():
    """Нулевой id Telegram не примет: черновик просто не появится."""
    assert all(ds.draft_id_for(c) != 0 for c in (0, 1, -100500, 7_000_000_000))


def test_thinking_goes_before_anything_else(api):
    _run(ds.thinking(api, "tok", 42, 7))
    assert api.named("sendMessageDraft") == [{"chat_id": 42, "draft_id": 7, "text": ""}], (
        "«Думаю…» — это пустой текст черновика, другой договорённости у Telegram нет")


def test_the_reveal_animates_one_and_the_same_draft(api):
    naps: list[float] = []

    async def _nap(sec):
        naps.append(sec)

    shown = _run(ds.reveal(api, "tok", 42, 7, "раз два три четыре пять шесть",
                           steps=3, pace=0.2, sleeper=_nap))
    drafts = api.named("sendMessageDraft")
    assert shown == 3 and len(drafts) == 3
    assert {d["draft_id"] for d in drafts} == {7}, (
        "разные id — это три черновика подряд, а не один дописываемый")
    assert naps == [0.2, 0.2], "после последнего куска ждать нечего: ответ уже готов"


def test_an_unknown_method_is_tried_once_and_never_again(api):
    api.unknown_method = True
    assert _run(ds.thinking(api, "tok", 42, 7)) is False
    assert _run(ds.reveal(api, "tok", 42, 7, "раз два три четыре", steps=3)) == 0
    assert len(api.named("sendMessageDraft")) == 1, (
        "метод не поддержан, а мы продолжаем ходить в Telegram на каждый ответ")
    assert not ds.supported("tok")


def test_nothing_is_sent_while_the_switch_is_off(api, monkeypatch):
    monkeypatch.setattr(ds, "enabled", lambda: False)
    assert _run(ds.thinking(api, "tok", 42, 7)) is False
    assert _run(ds.reveal(api, "tok", 42, 7, "раз два три", steps=3)) == 0
    assert api.calls == [], "выключенный рубильник всё равно ходит в Telegram"


def test_a_refusal_does_not_reach_the_caller(monkeypatch, api):
    async def _boom(*a, **k):
        raise RuntimeError("Telegram упал")

    from services import bot_api
    monkeypatch.setattr(bot_api, "_call", _boom)
    assert _run(ds.thinking(api, "tok", 42, 7)) is False
    assert _run(ds.reveal(api, "tok", 42, 7, "раз два три четыре", steps=3)) == 0


def test_the_text_never_exceeds_the_telegram_limit():
    long = "слово " * 2000
    assert all(len(p) <= ds.MAX_TEXT for p in ds.steps_of(long, steps=3))


# ── Где это включено ────────────────────────────────────────────────────────

def test_the_switch_is_on_the_platform_board():
    from services import platform_switches
    assert "draft_stream" in platform_switches.SWITCHES
    assert platform_switches.SWITCHES["draft_stream"][0] == ds.SWITCH
    titles = {s["key"]: s["title"] for s in platform_switches.view()}
    assert titles.get("draft_stream") == "Ответ потоком", (
        "рубильник не виден администратору — включить его будет нечем")


def test_the_selling_bot_thinks_out_loud_before_the_model():
    """Черновик обязан уходить ДО handle_incoming, иначе он бесполезен."""
    import inspect

    from services import auto_responder
    src = inspect.getsource(auto_responder)
    i_draft = src.index("_ds.thinking(")
    i_model = src.index("_bsp.handle_incoming(")
    assert i_draft < i_model, (
        "«Думаю…» показывается после ответа модели — клиент всё так же ждёт в тишине")
    assert "draft_id=_draft_id" in src, "поток не доходит до доставки ответа"


def test_the_real_message_still_goes_out():
    """Черновик эфемерен: доставка обязана остаться прежней."""
    import inspect

    from services import auto_responder, channel_dm
    deliver = inspect.getsource(auto_responder._deliver_sales_reply)
    assert "bot_api.send_message(" in deliver, (
        "настоящее сообщение пропало — у клиента останется исчезающий черновик")
    dm = inspect.getsource(channel_dm.handle)
    assert dm.index("draft_stream.reveal(") < dm.index("await send(http, token, route"), (
        "в личке канала черновик показывается после сообщения — это бессмыслица")


def test_the_animation_fits_inside_the_old_pause():
    """Шаг анимации — доля прежней паузы, иначе ответ придёт позже."""
    import inspect

    from services import auto_responder
    src = inspect.getsource(auto_responder._deliver_sales_reply)
    assert "pace=max(0.0, wait / max(1, steps))" in src, (
        "анимация идёт поверх паузы «печатает…» — ответ станет приходить позже")
    assert "await asyncio.sleep(0.0 if shown else wait)" in src, (
        "после показанной анимации мы ещё и ждём полную паузу")
