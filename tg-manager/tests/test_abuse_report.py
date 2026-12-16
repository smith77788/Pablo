"""Легитимная жалоба по почте: валидация, сборка письма, честные статусы.

Ключевые инварианты: доказательства — только ССЫЛКИ/ID (сам материал отклоняется),
«отправлено» не выдаётся за «заблокировано», отправка идёт одним письмом.
"""
from __future__ import annotations

import pytest

from services import abuse_report as ar
from tests.test_executors import FakePool
from tests.miniapp_source import miniapp_source


def _ok_data(**over):
    d = {"target": "@baduser", "category": "scam",
         "evidence": ["https://t.me/baduser/123", "https://t.me/baduser/456"],
         "context": "Публикует мошеннические схемы и выманивает предоплату у людей."}
    d.update(over)
    return d


def test_validate_ok():
    clean, errors = ar.validate_report(_ok_data())
    assert errors == []
    assert clean["category"] == "scam" and clean["target"]
    assert len(clean["evidence"]) == 2


def test_validate_requires_fields():
    _, e1 = ar.validate_report({"target": "", "category": "scam",
                                "evidence": ["t.me/x/1"], "context": "x" * 30})
    assert any("цель" in x.lower() for x in e1)
    _, e2 = ar.validate_report(_ok_data(category="nope"))
    assert any("категори" in x.lower() for x in e2)
    _, e3 = ar.validate_report(_ok_data(evidence=[]))
    assert any("ссыл" in x.lower() for x in e3)
    _, e4 = ar.validate_report(_ok_data(context="коротко"))
    assert any("опишите" in x.lower() for x in e4)


def test_validate_rejects_the_material_itself():
    # data:-URI и файл-вложение — это САМ материал, а не ссылка: отклоняем.
    clean, errors = ar.validate_report(_ok_data(
        category="csam",
        evidence=["data:image/jpeg;base64,/9j/4AAQSkZJRg==", "evil.mp4"]))
    assert clean is None
    assert any("сам материал" in x.lower() or "контент" in x.lower() for x in errors)


def test_is_evidence_ref():
    assert ar._is_evidence_ref("https://t.me/x/5") is True
    assert ar._is_evidence_ref("@channel") is True
    assert ar._is_evidence_ref("data:image/png;base64,AAAA") is False
    assert ar._is_evidence_ref("just words no link") is False


def test_recipients_and_escalation():
    assert ar.recipients_for("scam") == ["abuse@telegram.org"]
    assert ar.recipients_for("csam") == ["abuse@telegram.org"]
    esc = ar.escalation_for("csam")
    assert any("NCMEC" in x for x in esc) and any("IWF" in x for x in esc)
    assert ar.escalation_for("scam") == []


def test_compose_email_has_links_not_material():
    clean, _ = ar.validate_report(_ok_data())
    subject, body = ar.compose_email(clean, ref_id="AR-TEST")
    assert "AR-TEST" in subject and clean["target"] in subject
    assert "https://t.me/baduser/123" in body
    assert "not attached" in body.lower()  # явно сказано: материал не приложен


def test_legal_letter_goes_to_abuse_and_eu_dsa_representative():
    clean, _ = ar.validate_report(_ok_data())
    letters = ar.compose_legal_letters(clean, None, ref_id="AR-X",
                                       sender_email="me@example.com")
    assert letters and letters[0][0] == ["abuse@telegram.org", "dsa.telegram@edsr.eu"]


@pytest.mark.asyncio
async def test_card_is_fetched_when_the_client_does_not_send_it():
    """Mini App не шлёт card — письмо обязано само подтянуть карточку t.me."""
    fetched = {"username": "baduser", "display_name": "Bad", "avatar": b"\xff\xd8",
               "fetched": True}
    calls = []

    async def fake_fetch(url):
        calls.append(url)
        return dict(fetched)

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr("services.tg_card.fetch_tg_card", fake_fetch)
    try:
        card = await ar._ensure_card("@baduser", None)
        assert card["fetched"] and card["avatar"] == b"\xff\xd8"
        again = await ar._ensure_card("@baduser", card)
        assert again == card
    finally:
        monkeypatch.undo()
    assert calls == ["https://t.me/baduser"]


@pytest.mark.asyncio
async def test_multi_mailbox_fetches_the_card_once(monkeypatch):
    calls = []

    async def fake_fetch(url):
        calls.append(url)
        return {"username": "baduser", "fetched": True, "avatar": None}

    async def fake_mailbox(_pool, _owner, mailbox_id=None):
        return {"id": int(mailbox_id), "email": f"m{mailbox_id}@e.c",
                "smtp_host": "s", "smtp_port": 465, "smtp_pass": "",
                "auth_type": "oauth", "oauth_provider": "gmail",
                "oauth_refresh_token": "", "oauth_access_token": "",
                "oauth_expires_at": None}

    async def fake_send(mb, rcpts, subj, body):
        return True, ""

    async def fake_store(*a, **k):
        return None

    async def no_dup(*a, **k):
        return None

    monkeypatch.setattr("services.tg_card.fetch_tg_card", fake_fetch)
    monkeypatch.setattr(ar, "_primary_mailbox", fake_mailbox)
    monkeypatch.setattr(ar, "_store", fake_store)
    monkeypatch.setattr(ar, "find_recent_duplicate", no_dup)
    res = await ar.send_report_multi(FakePool(), 42, _ok_data(), [1, 2], send_fn=fake_send)
    assert res["sent"] == 2
    assert len(calls) == 1, f"карточку тянули {len(calls)} раз вместо одного"


def test_compose_csam_mentions_authorities():
    clean, _ = ar.validate_report(_ok_data(category="csam"))
    _, body = ar.compose_email(clean, ref_id="AR-X")
    assert "NCMEC" in body and "IWF" in body


@pytest.mark.asyncio
async def test_send_invalid_returns_invalid():
    res = await ar.send_report(FakePool(), 1, _ok_data(evidence=[]))
    assert res["status"] == "invalid" and res["errors"]


@pytest.mark.asyncio
async def test_send_no_mailbox():
    res = await ar.send_report(FakePool(fetchrow=None), 42, _ok_data())
    assert res["status"] == "no_mailbox"
    assert "подключ" in res["message"].lower()
    assert "abuse@telegram.org" in res["recipients"]


@pytest.mark.asyncio
async def test_send_sent_is_not_a_block_confirmation():
    mailbox = {"id": 1, "email": "me@example.com", "smtp_host": "smtp", "smtp_port": 587,
               "smtp_pass": "", "auth_type": "oauth", "oauth_provider": "gmail",
               "oauth_refresh_token": "", "oauth_access_token": "", "oauth_expires_at": None}
    calls = {}

    async def fake_send(mb, rcpts, subj, body):
        calls["to"] = rcpts
        return True, ""
    res = await ar.send_report(FakePool(fetchrow=mailbox), 42, _ok_data(), send_fn=fake_send)
    assert res["status"] == "sent"
    assert res["status"] not in ("blocked", "removed", "banned")
    assert "не подтверждение удаления" in res["note"].lower()
    # Одно письмо — abuse@ и представитель ЕС по DSA (Art. 16).
    assert calls["to"] == ["abuse@telegram.org", "dsa.telegram@edsr.eu"]


@pytest.mark.asyncio
async def test_send_failed_is_honest():
    mailbox = {"id": 1, "email": "me@example.com", "smtp_host": "smtp", "smtp_port": 587,
               "smtp_pass": "", "auth_type": "oauth", "oauth_provider": "gmail",
               "oauth_refresh_token": "", "oauth_access_token": "", "oauth_expires_at": None}

    async def fake_send(mb, rcpts, subj, body):
        return False, "smtp down"
    res = await ar.send_report(FakePool(fetchrow=mailbox), 42, _ok_data(), send_fn=fake_send)
    assert res["status"] == "send_failed" and res["error"] == "smtp down"


@pytest.mark.asyncio
async def test_multi_mailbox_sends_from_each_without_mid_batch_duplicate():
    """Выбор ящиков — письмо с КАЖДОГО, а не только с первого.

    После успеха первого ящика дедуп по fingerprint считал остальные повтором
    и молча не отправлял: «отправить с 3 ящиков» превращалось в одно письмо.
    """
    mailboxes = {
        11: {"id": 11, "email": "a@example.com", "smtp_host": "smtp", "smtp_port": 465,
             "smtp_pass": "", "auth_type": "oauth", "oauth_provider": "gmail",
             "oauth_refresh_token": "", "oauth_access_token": "", "oauth_expires_at": None},
        22: {"id": 22, "email": "b@example.com", "smtp_host": "smtp", "smtp_port": 465,
             "smtp_pass": "", "auth_type": "oauth", "oauth_provider": "gmail",
             "oauth_refresh_token": "", "oauth_access_token": "", "oauth_expires_at": None},
    }
    sent_from: list[str] = []
    stored: list[str] = []

    async def fake_mailbox(_pool, _owner, mailbox_id=None):
        return mailboxes.get(int(mailbox_id)) if mailbox_id is not None else None

    async def fake_send(mb, rcpts, subj, body):
        sent_from.append(mb["email"])
        return True, ""

    async def fake_store(_pool, _owner, clean, ref_id, **kw):
        # Каждый ящик пишет свою строку — и это не должно блокировать следующий.
        stored.append(f"{ref_id}:{kw.get('status')}")

    async def no_dup(*a, **k):
        return None

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(ar, "_primary_mailbox", fake_mailbox)
    monkeypatch.setattr(ar, "_store", fake_store)
    monkeypatch.setattr(ar, "find_recent_duplicate", no_dup)
    try:
        res = await ar.send_report_multi(
            FakePool(), 42, _ok_data(), [11, 22], send_fn=fake_send)
    finally:
        monkeypatch.undo()
    assert res["status"] == "sent" and res["sent"] == 2 and res["failed"] == 0
    assert sent_from == ["a@example.com", "b@example.com"]
    assert len(stored) == 2
    assert [r["status"] for r in res["results"]] == ["sent", "sent"]


@pytest.mark.asyncio
async def test_multi_mailbox_still_blocks_an_actual_repeat():
    """Повтор того же дела — по-прежнему не уходит ни с одного ящика."""
    seen: list[str] = []

    async def fake_mailbox(_pool, _owner, mailbox_id=None):
        return {"id": int(mailbox_id or 1), "email": "x@example.com",
                "smtp_host": "smtp", "smtp_port": 465, "smtp_pass": "",
                "auth_type": "oauth", "oauth_provider": "gmail",
                "oauth_refresh_token": "", "oauth_access_token": "",
                "oauth_expires_at": None}

    async def fake_send(mb, rcpts, subj, body):
        seen.append(mb["email"])
        return True, ""

    async def fake_store(*a, **k):
        return None

    async def yes_dup(*a, **k):
        return {"ref_id": "AR-OLD", "status": "sent", "created_at": "2026-01-01T00:00:00"}

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(ar, "_primary_mailbox", fake_mailbox)
    monkeypatch.setattr(ar, "_store", fake_store)
    monkeypatch.setattr(ar, "find_recent_duplicate", yes_dup)
    try:
        res = await ar.send_report_multi(
            FakePool(), 42, _ok_data(), [1, 2], send_fn=fake_send)
    finally:
        monkeypatch.undo()
    assert res["status"] == "needs_review"
    assert seen == [] and res["sent"] == 0


@pytest.mark.asyncio
async def test_multi_mailbox_sends_after_in_app_journal_in_the_same_request():
    """Аккаунты + ящики в одном запросе: письма не дублируют in-app журнал.

    in-app ветка кладёт abuse_reports с тем же evidence_fingerprint. Без
    `check_duplicate=False` send_report_multi считал письма повтором только
    что созданного in-app дела и не отправлял ни одного.
    """
    sent: list[str] = []

    async def fake_mailbox(_pool, _owner, mailbox_id=None):
        return {"id": int(mailbox_id), "email": f"m{mailbox_id}@example.com",
                "smtp_host": "smtp", "smtp_port": 465, "smtp_pass": "",
                "auth_type": "oauth", "oauth_provider": "gmail",
                "oauth_refresh_token": "", "oauth_access_token": "",
                "oauth_expires_at": None}

    async def fake_send(mb, rcpts, subj, body):
        sent.append(mb["email"])
        return True, ""

    async def fake_store(*a, **k):
        return None

    async def dup_after_in_app(_pool, _owner, clean, **k):
        # Журнал in-app уже лежит — fingerprint совпадает.
        return {"ref_id": "AR-INAPP", "status": "submitted",
                "created_at": "2026-01-01T00:00:00"}

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(ar, "_primary_mailbox", fake_mailbox)
    monkeypatch.setattr(ar, "_store", fake_store)
    monkeypatch.setattr(ar, "find_recent_duplicate", dup_after_in_app)
    try:
        res = await ar.send_report_multi(
            FakePool(), 42, _ok_data(), [11, 22], send_fn=fake_send,
            check_duplicate=False)
    finally:
        monkeypatch.undo()
    assert res["status"] == "sent" and res["sent"] == 2
    assert sent == ["m11@example.com", "m22@example.com"]


def test_complaint_submit_skips_duplicate_recheck_for_mailboxes():
    """Ручка жалобы обязана слать письма без повторного дедупа (in-app уже лёг)."""
    import ast
    from pathlib import Path
    src = Path(ar.__file__).with_name("mini_app_protection.py").read_text("utf-8")
    tree = ast.parse(src)
    calls = [n for n in ast.walk(tree)
             if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "send_report_multi"]
    assert calls, "send_report_multi не найден в mini_app_protection"
    for call in calls:
        keys = {kw.arg for kw in call.keywords}
        assert "check_duplicate" in keys, (
            "complaint_submit зовёт send_report_multi без check_duplicate=False — "
            "письма после in-app снова станут «дублем»")
        assert any(kw.arg == "check_duplicate" and getattr(kw.value, "value", None) is False
                   for kw in call.keywords), "check_duplicate должен быть False"


def test_complaint_ui_shows_the_server_message_not_a_blank_refusal():
    """needs_review / no_mailbox обязаны донести message сервера, а не «не отправлено»."""
    from pathlib import Path
    html = Path(ar.__file__).resolve().parents[1] / "mini_app" / "index.html"
    src = miniapp_source()
    block = src.split("const email = r && r.email;", 1)[1].split("if (r && r.ok)", 1)[0]
    assert "email.message" in block and "email.status" in block, (
        "UI жалоб теряет message/status писем:\n" + block)


def test_image_subtype_detects_real_magic():
    assert ar._image_subtype(b"\x89PNG\r\n\x1a\nxxxx") == "png"
    assert ar._image_subtype(b"GIF89a") == "gif"
    assert ar._image_subtype(b"\xff\xd8\xff\xd9") == "jpeg"


def test_oauth_smtp_still_attaches_the_avatar():
    """OAuth-ящик не должен терять вложение: раньше MIME с аватаром выбрасывался.

    `_smtp_send_image_sync` собирал MIMEMultipart с картинкой, а ветка oauth
    уходила в `_smtp_send_sync` с голым body — правообладатель получал письмо
    без иллюстрации профиля.
    """
    import smtplib as _smtplib

    sent: list[str] = []

    class _FakeSMTP:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def starttls(self):
            return None

        def login(self, *a, **k):
            raise AssertionError("oauth не должен уходить в login")

        def docmd(self, *a, **k):
            return 235, "ok"

        def sendmail(self, from_addr, to_addr, raw):
            sent.append(raw)

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(_smtplib, "SMTP", _FakeSMTP)
    monkeypatch.setattr(_smtplib, "SMTP_SSL", _FakeSMTP)
    try:
        ok, err = ar._smtp_send_image_sync(
            "smtp.example.com", 587, "me@example.com", "token",
            "me@example.com", "brand@example.com",
            "Subject", "Body", "oauth",
            image=b"\xff\xd8\xff\xd9", filename="ava.jpg")
    finally:
        monkeypatch.undo()
    assert ok and not err
    assert sent, "письмо не ушло"
    raw = sent[0]
    assert "ava.jpg" in raw or "image/jpeg" in raw or "image/" in raw, (
        f"аватар не приложен к oauth-письму:\n{raw[:400]}")
    assert "Body" in raw or "Qm9keQ==" in raw  # plain или base64 «Body»


def test_migration_registered():
    import os
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    assert os.path.exists(os.path.join(root, "schema_v303_abuse_reports.sql"))
    manifest = open(os.path.join(root, "schema_checksums.txt"), encoding="utf-8").read()
    assert "schema_v303_abuse_reports.sql" in manifest
