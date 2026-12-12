"""Дела о нарушениях: поведение, а не «строка есть в исходнике».

Покрыто поведенчески (unit/mock): связка доказательств, статусы, дедуп.
Интеграция с реальным Postgres — tests/*_postgres.py в CI (INFRAGRAM_TEST_DSN).
"""
from __future__ import annotations

import asyncio

import pytest

from services import abuse_report as ar
from services import report_case as rc


def test_submitted_status_never_claims_moderation():
    assert rc.is_moderation_outcome("submitted") is False
    assert rc.is_moderation_outcome("sent") is False
    for st in (rc.DRAFT, rc.NEEDS_REVIEW, rc.INSUFFICIENT_EVIDENCE, rc.CONFIRMED,
               rc.SUBMITTED, rc.SEND_FAILED, rc.UNKNOWN):
        label = rc.ui_status(st).lower()
        assert "одобрен" not in label
        assert "рассмотрел" not in label
        assert not ("блокиров" in label and "не " not in label and "решение" not in label)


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


@pytest.mark.asyncio
async def test_validate_report_preserves_category_and_writes_warnings():
    clean, errs = ar.validate_report({
        "target": "@abcdef", "category": "intimate",
        "evidence": ["https://t.me/abcdef/3"],
        "context": "Интимные материалы без согласия опубликованы в канале.",
    })
    assert not errs
    assert clean["category"] == "intimate"
    assert ar.tg_reason_for(clean["category"]) == "porn"


class _DupPool:
    def __init__(self, dup_row=None):
        self.dup_row = dup_row
        self.inserted = None

    async def fetchrow(self, q, *a):
        if "evidence_fingerprint" in q:
            return self.dup_row
        return None

    async def execute(self, q, *a):
        self.inserted = a
        return "INSERT 0 1"

    async def fetch(self, q, *a):
        return []


@pytest.mark.asyncio
async def test_send_report_duplicate_is_needs_review_not_resend():
    class Row(dict):
        pass
    dup = Row(ref_id="AR-OLD", status="submitted", created_at=None)
    # .keys() for dict works
    pool = _DupPool(dup_row=dup)
    clean, _ = ar.validate_report({
        "target": "@abcdef", "category": "spam",
        "evidence": ["https://t.me/abcdef/1"],
        "context": "Массовая нежелательная рассылка в личные сообщения пользователям.",
    })
    res = await ar.send_report(pool, 42, clean)
    assert res["status"] == "needs_review"
    assert res["duplicate_of"]["ref_id"] == "AR-OLD"


def test_history_keys_safe_on_partial_rows():
    class R(dict):
        pass
    rows = [R(ref_id="AR-2", target="@b", category="csam", status="send_failed",
              recipient="x", created_at=None, sent_at=None)]
    hist = asyncio.new_event_loop().run_until_complete(ar.history(_P(rows), 42))
    assert hist and hist[0]["status"] == "send_failed"
    assert hist[0]["moderation_outcome"] is None


class _P:
    def __init__(self, rows):
        self.rows = rows

    async def fetch(self, q, *a):
        return self.rows
