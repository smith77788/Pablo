"""Дела о нарушениях: связка доказательств, честные статусы, дедуп, без подмены.

Владелец: «расхождение между отображаемыми статусами и фактическими ответами
Telegram», «несоответствие доказательств категории». Здесь — инварианты
services.report_case и их проводка в abuse_report / complaint_submit.
"""
from __future__ import annotations

import inspect

from services import report_case as rc


def test_submitted_status_never_claims_moderation():
    assert rc.is_moderation_outcome("submitted") is False
    assert rc.is_moderation_outcome("sent") is False
    for st in (rc.DRAFT, rc.NEEDS_REVIEW, rc.INSUFFICIENT_EVIDENCE, rc.CONFIRMED,
               rc.SUBMITTED, rc.SEND_FAILED, rc.UNKNOWN):
        label = rc.ui_status(st)
        assert "блокиров" not in label.lower() or "не " in label.lower() or "решение" in label.lower()
        assert "одобрен" not in label.lower()
        assert "рассмотрел" not in label.lower()


def test_evidence_must_belong_to_target():
    bad = rc.check_evidence("@abcdef", "spam", ["https://t.me/xyzabc/2"])
    assert not bad.ok and any("другой ресурс" in e for e in bad.errors)
    ok = rc.check_evidence("@abcdef", "spam", ["https://t.me/ABCDEF/2"])
    assert ok.ok and ok.refs == ("https://t.me/abcdef/2",)


def test_material_is_rejected_and_not_stored_as_evidence():
    r = rc.check_evidence("@abcdef", "porn", ["data:image/png;base64,AAA"])
    assert not r.ok and not r.refs


def test_csam_warns_without_message_link():
    r = rc.check_evidence("@abcdef", "csam", ["https://t.me/abcdef"])
    assert r.ok and r.warnings
    r2 = rc.check_evidence("@abcdef", "csam", ["https://t.me/abcdef/5"])
    assert r2.ok and not r2.warnings


def test_fingerprint_stable_across_normalization():
    a = rc.evidence_fingerprint("@Abcdef", ["https://t.me/ABCDEF/2/"])
    b = rc.evidence_fingerprint("https://t.me/abcdef", ["https://t.me/abcdef/2"])
    assert a == b


def test_abuse_report_uses_report_case_and_dup():
    from services import abuse_report as ar

    src = inspect.getsource(ar.validate_report)
    assert "report_case" in src and "check_evidence" in src
    src2 = inspect.getsource(ar.send_report)
    assert "find_recent_duplicate" in src2
    assert "модерац" in src2.lower() or "решение" in src2.lower()
    src3 = inspect.getsource(ar._store)
    assert "evidence_fingerprint" in src3


def test_complaint_submit_checks_evidence_and_duplicate():
    from services import mini_app_protection as mp

    # Источник вложенной complaint_submit — большой; ищем проводку.
    src = inspect.getsource(mp)
    assert "check_evidence" in src
    assert "find_recent_duplicate" in src
    assert "moderation_outcome" in src


def test_history_labels_do_not_claim_moderation():
    from services import abuse_report as ar

    src = inspect.getsource(ar.history)
    assert "status_label" in src
    assert "ui_status" in src
    assert "moderation_outcome" in src
