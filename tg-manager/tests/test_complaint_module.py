"""Единый модуль Жалоб: одна категория → оба вектора, мультиотправка писем.

Владелец просил единый модуль: выбрать один/несколько аккаунтов флота и
один/несколько почтовых ящиков, по одной категории уходит и in-app жалоба, и
письмо(а) в компетентный орган с автоподстановкой текста. Здесь — backend-
инварианты этого модуля (frontend-проводка проверяется статически отдельно).
"""
from __future__ import annotations

import pytest

from services import abuse_report as ar
from tests.test_executors import FakePool

_MAILBOX = {"id": 1, "email": "me@example.com", "smtp_host": "smtp", "smtp_port": 587,
            "smtp_pass": "", "auth_type": "oauth", "oauth_provider": "gmail",
            "oauth_refresh_token": "", "oauth_access_token": "", "oauth_expires_at": None}


def _ok_data(**over):
    d = {"target": "@baduser", "category": "scam",
         "evidence": ["https://t.me/baduser/123"],
         "context": "Публикует мошеннические схемы и выманивает предоплату у людей."}
    d.update(over)
    return d


# ── Единый список категорий ведёт оба вектора ──────────────────────────────

def test_every_category_maps_to_an_inapp_reason():
    """Каждая категория даёт повод MTProto-жалобы флотом из закрытого списка."""
    from services.reporter_engine import REPORT_REASONS
    for cat in ar.CATEGORIES:
        reason = ar.tg_reason_for(cat)
        assert reason in REPORT_REASONS, (cat, reason)


def test_csam_uses_the_child_reason_not_generic():
    """CSAM обязан подаваться по профильному поводу, а не 'other'/'spam'."""
    assert ar.tg_reason_for("csam") == "childabuse"
    from services.reporter_engine import _get_reason
    # повод резолвится в реальный (под заглушкой — непустой) InputReportReason
    assert _get_reason("childabuse") is not None


def test_tg_reason_falls_back_for_unknown_category():
    assert ar.tg_reason_for("no-such-category") == "other"


def test_categories_public_exposes_tg_reason():
    pub = ar.categories_public()
    assert pub and all("tg_reason" in c and "key" in c and "label" in c for c in pub)


# ── Мультиотправка писем: по одному письму с каждого выбранного ящика ───────

@pytest.mark.asyncio
async def test_multi_send_sends_from_each_selected_mailbox():
    calls = []

    async def fake_send(mb, rcpts, subj, body):
        calls.append(rcpts)
        return True, ""

    res = await ar.send_report_multi(
        FakePool(fetchrow=_MAILBOX), 42, _ok_data(), [1, 2, 3], send_fn=fake_send)
    assert res["status"] == "sent"
    assert res["sent"] == 3 and res["failed"] == 0
    assert len(calls) == 3  # ровно по письму на каждый ящик
    assert len(res["results"]) == 3


@pytest.mark.asyncio
async def test_multi_send_dedups_mailbox_ids():
    async def fake_send(mb, rcpts, subj, body):
        return True, ""
    res = await ar.send_report_multi(
        FakePool(fetchrow=_MAILBOX), 42, _ok_data(), [1, 1, 1], send_fn=fake_send)
    assert res["requested"] == 1 and res["sent"] == 1


@pytest.mark.asyncio
async def test_multi_send_is_honest_on_invalid_data_and_sends_nothing():
    calls = []

    async def fake_send(mb, rcpts, subj, body):
        calls.append(1)
        return True, ""
    # нет доказательной ссылки → письмо не собрать: не шлём НИ ОДНОГО
    res = await ar.send_report_multi(
        FakePool(fetchrow=_MAILBOX), 42, _ok_data(evidence=[]), [1, 2],
        send_fn=fake_send)
    assert res["status"] == "invalid" and res["sent"] == 0
    assert calls == []


@pytest.mark.asyncio
async def test_multi_send_reports_no_mailbox_without_false_success():
    async def fake_send(mb, rcpts, subj, body):
        return True, ""
    # ящик не найден (fetchrow=None) → no_mailbox, а не 'sent'
    res = await ar.send_report_multi(
        FakePool(fetchrow=None), 42, _ok_data(), [7], send_fn=fake_send)
    assert res["sent"] == 0 and res["no_mailbox"] == 1
    assert res["status"] != "sent"


@pytest.mark.asyncio
async def test_multi_send_requires_at_least_one_mailbox():
    res = await ar.send_report_multi(FakePool(fetchrow=_MAILBOX), 42, _ok_data(), [])
    assert res["status"] == "invalid" and res["requested"] == 0


# ── «1 аккаунт вместо среза» объясняется, а не молчит ──────────────────────

def test_mass_report_explains_why_fewer_accounts_ran():
    """Жалоба владельца: операция взяла 1 аккаунт из выбранного среза без
    объяснения. Теперь исход РАСКЛАДЫВАЕТ остаток по причинам (кулдаун/спамблок/
    риск-пульс/занятость), а не оставляет владельца гадать."""
    import inspect
    from services import op_worker
    src = inspect.getsource(op_worker._exec_mass_report)
    # явный выбор владельца (account_ids) против реально отработавших (used_ids)
    assert "used_ids = {int(a[\"id\"]) for a in accounts}" in src
    # раскладываем, почему из выбранного пошло меньше
    assert "_diagnose_unused_accounts(" in src
    assert '"unused_reasons"' in src


# ── Повод не теряется по пути «категория → MTProto» ─────────────────────────

def test_every_tg_reason_survives_all_three_maps():
    """`porn` и другие ключи обязаны резолвиться в реальный ReportReason.

    Поломка: у report_peer_deep_v2 ключ был только `pornography`, а единый
    модуль Жалоб шлёт `porn` (abuse_report.tg_reason_for) → жалоба на порно
    уходила как Other. Три карты (reporter_engine, report_peer_deep,
    report_peer_deep_v2) обязаны принимать ОДНИ и те же ключи.
    """
    import inspect

    from services import account_manager as am
    from services import reporter_engine as rep

    for cat in ar.CATEGORIES:
        reason = ar.tg_reason_for(cat)
        assert reason in rep.REPORT_REASONS, (cat, reason)
    # Карта v2: `porn` рядом с `pornography` — не «только длинный алиас».
    src = inspect.getsource(am.report_peer_deep_v2)
    assert '"porn": InputReportReasonPornography()' in src, (
        "report_peer_deep_v2 обязан принимать ключ `porn` из единых Жалоб")
    # reporter_engine._get_reason резолвит без фолбэка на Spam для porn.
    assert rep._get_reason("porn") is not None
    assert rep._get_reason("childabuse") is not None


def test_complaint_screen_wires_unified_submit():
    """Экран «Жалобы» обязан звать /api/miniapp/complaint/submit, а не только
    готовить черновик. Раньше backend был, UI его не вызывал — владелец тратил
    время на «черновик», а жалоба не уходила."""
    from pathlib import Path

    html = (Path(__file__).resolve().parents[1] / "mini_app" / "index.html").read_text()
    assert "/api/miniapp/complaint/submit" in html
    assert "submitComplaintUnified" in html
    assert 'id="cmpFleetPick"' in html and 'id="cmpMailboxPick"' in html
    # Черновик остаётся отдельным честным путём (тест test_manual_complaint_draft).
    assert "function submitComplaint()" in html


# ── Никакой подмены повода: неизвестный ключ → Other, не Spam ───────────────

def test_unknown_reason_never_becomes_spam():
    """Незнакомый/новый ключ повода обязан давать Other.

    Раньше reporter_engine._get_reason и report_peer клали Spam — то есть
    подменяли реальную причину на более частую. Это ровно то, что запрещено.
    """
    import inspect

    from services import account_manager as am
    from services import reporter_engine as rep

    src = inspect.getsource(rep._get_reason)
    assert "get(reason_key, InputReportReasonOther())" in src
    assert "get(reason_key, InputReportReasonSpam())" not in src
    src2 = inspect.getsource(am.report_peer)
    assert "InputReportReasonOther())" in src2
    assert "get(reason, InputReportReasonSpam())" not in src2


def test_csam_key_resolves_to_child_abuse_reason():
    import inspect

    from services import reporter_engine as rep
    from services.report_target import select_report_option

    src = inspect.getsource(rep._get_reason)
    assert '"csam"' in src and '"childabuse"' in src
    assert src.split('"csam"')[1].split("\n")[0].find("ChildAbuse") >= 0
    assert src.split('"childabuse"')[1].split("\n")[0].find("ChildAbuse") >= 0

    class _Opt:
        def __init__(self, text, option):
            self.text, self.option = text, option
    opts = [_Opt("Спам", b"spam"), _Opt("Child sexual abuse", b"csam"), _Opt("Other", b"other")]
    # csam выбирает детскую опцию, а не «Other» и не порно
    assert select_report_option(opts, "csam") == b"csam"
    assert select_report_option(opts, "childabuse") == b"csam"
    # порно — НЕ детскую (даже если «SEXUAL» есть в тексте)
    assert select_report_option(opts, "porn") == b"other"


def test_report_paths_use_shared_target_resolver():
    """Все двери жалоб обязаны звать services.report_target.resolve_report_target
    (t.me / приватный инвайт / @username), а не голый get_entity(lstrip @)."""
    import inspect

    from services import account_manager as am
    from services import reporter_engine as rep

    for fn in (am.report_peer, am.report_peer_deep, am.report_peer_deep_v2,
               rep.report_peer, rep.report_message):
        src = inspect.getsource(fn)
        assert ("resolve_report_target" in src) or ("_resolve_peer" in src), fn.__name__
        assert 'get_entity(peer_username.lstrip("@"))' not in src, fn.__name__


def test_messages_report_uses_option_not_reason():
    """Текущий layers messages.report: option:bytes + ReportResult, не reason:ReportReason."""
    import inspect

    from services import report_target as rt

    src = inspect.getsource(rt.submit_message_report)
    assert "option=option" in src or "option=add_option" in src
    assert "reason=" not in src.split("def submit_message_report")[1][:800]
    # select_report_option: только совпадающий повод или «Другое», без перебора
    src2 = inspect.getsource(rt.select_report_option)
    assert "for opt in options" in src2
    assert "return None" in src2
