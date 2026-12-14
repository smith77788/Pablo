"""Жалоба идёт СТРОГО по реальному поводу — без подмены на более тяжёлую причину.

Владелец: «модули, отправляющие жалобы, делают это неправильно, в том числе сами
причины». Две поломки:

1. `messages.report` на текущем слое Telegram — опционный (`option:bytes` →
   `ReportResult`), а не `reason:ReportReason`. Массовый модуль
   (`reporter_engine.report_message`) слал старый формат → TypeError до
   отправки, жалоба на сообщения не уходила вообще.
2. Движки добавляли к поводу более тяжёлые причины (порнография → ещё и насилие
   над детьми), а опционный поток перебирал все варианты подряд, пока какой-то
   пройдёт, — жалоба уходила под чужой, более тяжёлой причиной.

Эти тесты сторожат честный выбор повода и то, что сломанный/эскалирующий код не
вернулся. Общее ядро выбора опции — services.report_target (один код на оба
движка), поэтому поведение проверяется на нём напрямую.
"""
from __future__ import annotations

import inspect

import pytest

from services import report_target as rt


# ── Фейковые типы ответа messages.report (как телетон, но простые классы) ────
class _Opt:
    def __init__(self, text: str, option: bytes) -> None:
        self.text = text
        self.option = option


class _Choose:
    """ReportResultChooseOption — несёт .options."""

    def __init__(self, options: list, title: str = "Выберите повод") -> None:
        self.options = options
        self.title = title


class _AddComment:
    """ReportResultAddComment — несёт .option."""

    def __init__(self, option: bytes) -> None:
        self.option = option


class _Reported:
    """ReportResultReported — без полей."""


class _Req:
    """Фейковый request_cls: запоминает выбранную опцию и комментарий."""

    def __init__(self, peer, id, option, message) -> None:  # noqa: A002
        self.peer = peer
        self.id = id
        self.option = option
        self.message = message


class _Client:
    def __init__(self, responder) -> None:
        self._responder = responder
        self.sent: list[tuple[bytes, str]] = []

    async def __call__(self, req):
        self.sent.append((req.option, req.message))
        return self._responder(req.option)


# ── select_report_option: только совпадающий повод, иначе «Другое», иначе None ─

def test_matching_reason_is_chosen():
    opts = [_Opt("Спам", b"spam"), _Opt("Насилие над детьми", b"csam"),
            _Opt("Другое", b"other")]
    assert rt.select_report_option(opts, "spam") == b"spam"


def test_falls_back_to_other_never_to_heavier():
    """Нет своего повода среди опций → честное «Другое», а НЕ тяжёлая категория."""
    opts = [_Opt("Насилие над детьми", b"csam"), _Opt("Насилие", b"violence"),
            _Opt("Другое", b"other")]
    assert rt.select_report_option(opts, "spam") == b"other"


def test_refuses_when_no_honest_option():
    """Ни своего повода, ни «Другого» — жалоба НЕ уходит под чужой тяжёлой причиной."""
    opts = [_Opt("Насилие над детьми", b"csam"), _Opt("Насилие", b"violence")]
    assert rt.select_report_option(opts, "spam") is None


def test_child_option_not_grabbed_by_other_reasons():
    """«Насилие над детьми» не выбирается под спам/насилие/порно по ошибке."""
    opts = [_Opt("Child sexual abuse", b"csam")]
    for reason in ("spam", "violence", "pornography", "drugs"):
        assert rt.select_report_option(opts, reason) is None, reason
    # и наоборот — реальный детский повод находится
    assert rt.select_report_option(opts, "childabuse") == b"csam"


def test_porn_and_pornography_are_the_same_reason():
    opts = [_Opt("Порнография 18+", b"p"), _Opt("Другое", b"o")]
    assert rt.select_report_option(opts, "porn") == b"p"
    assert rt.select_report_option(opts, "pornography") == b"p"


# ── submit_message_report: проходит по совпадающему поводу, не перебирает все ──

@pytest.mark.asyncio
async def test_submit_picks_matching_then_reports():
    def responder(option: bytes):
        if option == b"":
            return _Choose([_Opt("Спам", b"spam"),
                            _Opt("Насилие над детьми", b"csam")])
        if option == b"spam":
            return _Reported()
        raise AssertionError(f"не тот повод: {option!r}")

    client = _Client(responder)
    ok = await rt.submit_message_report(client, _Req, "peer", [1], "spam", "текст")
    assert ok is True
    # отрепортили именно спамом, а не детским контентом
    assert (b"spam", "текст") in client.sent
    assert all(opt != b"csam" for opt, _ in client.sent)


@pytest.mark.asyncio
async def test_submit_refuses_rather_than_substitute_heavier():
    """Нет совпадающего/честного повода → False и НИ одной жалобы под тяжёлой."""
    calls: list[bytes] = []

    def responder(option: bytes):
        calls.append(option)
        if option == b"":
            return _Choose([_Opt("Насилие над детьми", b"csam"),
                            _Opt("Насилие", b"violence")])
        raise AssertionError(f"жалоба ушла под чужим поводом: {option!r}")

    client = _Client(responder)
    ok = await rt.submit_message_report(client, _Req, "peer", [1], "spam", "текст")
    assert ok is False
    # только первичный запрос списка опций (пустой option), никакого перебора
    assert calls == [b""]


@pytest.mark.asyncio
async def test_submit_handles_add_comment_step():
    def responder(option: bytes):
        if option == b"":
            return _Choose([_Opt("Спам", b"spam")])
        if option == b"spam":
            return _AddComment(b"spam2")
        if option == b"spam2":
            return _Reported()
        raise AssertionError(option)

    client = _Client(responder)
    ok = await rt.submit_message_report(client, _Req, "peer", [1], "spam", "детали")
    assert ok is True
    # комментарий дослан на финальном шаге
    assert (b"spam2", "детали") in client.sent


# ── Анти-регресс: сломанный/эскалирующий код не вернулся ──────────────────────

def test_mass_report_message_uses_option_flow_not_old_reason():
    from services import reporter_engine
    src = inspect.getsource(reporter_engine.report_message)
    assert "submit_message_report" in src
    # старый сломанный вызов messages.report(reason=…) убран
    assert "reason=reason" not in src


def test_strike_deep_v2_does_not_escalate_reason():
    from services import account_manager
    src = inspect.getsource(account_manager.report_peer_deep_v2)
    assert "_escalation" not in src
    # повод ровно один — тот, что выбрал оператор
    assert "all_reasons: list = [tg_reason]" in src


def test_strike_deep_v1_does_not_escalate_reason():
    from services import account_manager
    src = inspect.getsource(account_manager.report_peer_deep)
    assert "_escalation" not in src


def test_both_engines_share_the_option_selector():
    """Выбор повода — одно ядро (report_target), а не копии в движках."""
    from services import account_manager, reporter_engine
    assert "submit_message_report" in inspect.getsource(reporter_engine)
    assert "submit_message_report" in inspect.getsource(
        account_manager.report_peer_deep_v2)
