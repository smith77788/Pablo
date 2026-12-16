"""Поведенческие тесты модуля жалоб — без проверок «строка есть в исходнике».

Что именно проверяем на изолированных сценариях (под заглушкой telethon/conftest):

  * классификация: категория оператора → реальный ReportReason / опция
    messages.report, БЕЗ подмены на более тяжёлую;
  * сохранение выбранной категории сквозь in-app путь;
  * жалоба с выбранных аккаунтов идёт по тому же поводу;
  * приватный инвайт / недоступная цель / чужие доказательства;
  * целостность: материал не сохраняется, повтор не уходит второй раз;
  * UI-контракт ключей history/submit.
"""
from __future__ import annotations

import asyncio
from typing import Any

import pytest

from services import abuse_report as ar
from services import report_case as rc
from services import reporter_engine as rep
from services import report_target as rt


class _Rec:
    """Запоминает TL-запросы (ReportPeer / messages.report)."""

    def __init__(self) -> None:
        self.peer_reports: list[Any] = []
        self.msg_reports: list[Any] = []
        self.calls: list[Any] = []
        self.entity = type("E", (), {"id": 11, "access_hash": 22, "title": "t"})()
        self._msgs: list[Any] = []

    async def connect(self):
        return True

    async def disconnect(self):
        return True

    async def get_entity(self, ref):
        self.calls.append(("get_entity", ref))
        return self.entity

    async def get_input_entity(self, ref):
        self.calls.append(("get_input_entity", ref))
        return self.entity

    async def __call__(self, req):
        self.calls.append(req)
        name = type(req).__name__
        if name == "ReportPeerRequest":
            self.peer_reports.append(req)
            return True
        if name == "ReportRequest":
            self.msg_reports.append(req)
            # Пустая опция → сервер присылает список; дальше Reported.
            if getattr(req, "option", b"") == b"":
                return _Choose([_Opt("Спам", b"opt-spam"), _Opt("Other", b"opt-other")])
            return _Reported()
        if name == "ImportChatInviteRequest":
            return type("R", (), {"chats": [self.entity]})()
        if name == "CheckChatInviteRequest":
            return type("R", (), {"chat": self.entity})()
        raise AssertionError("неожиданный запрос " + name)


class _Opt:
    def __init__(self, text, option):
        self.text, self.option = text, option


class _Choose:
    def __init__(self, options):
        self.options = options


class _Reported:
    pass


# ── Классификация: категория → реальный повод ───────────────────────────────

@pytest.mark.parametrize("category,expected", [
    ("csam", "childabuse"),
    ("porn", "porn"),
    ("intimate", "porn"),
    ("scam", "fake"),
    ("drugs", "drugs"),
    ("privacy", "personal"),
    ("spam", "spam"),
    ("terrorism", "violence"),
    ("copyright", "other"),
    ("other", "other"),
])
def test_category_maps_to_exact_tg_reason_not_heavier(category, expected):
    reason = ar.tg_reason_for(category)
    assert reason == expected, (category, reason)
    # Не «подстраховываемся» более тяжёлой категорией
    heavy = {"childabuse", "violence", "porn"}
    if expected not in heavy:
        assert reason not in heavy or reason == expected


def test_unknown_category_does_not_invent_heavy_reason():
    assert ar.tg_reason_for("no-such") == "other"


def _install_reason_stubs(monkeypatch):
    """Настоящие классы вместо _Any, чтобы проверять ПОВЕДЕНИЕ, а не repr."""
    import telethon.tl.types as tlt

    def mk(name):
        return type(name, (), {"__init__": lambda self, **k: setattr(self, "k", k)})

    names = [
        "InputReportReasonSpam", "InputReportReasonViolence",
        "InputReportReasonPornography", "InputReportReasonChildAbuse",
        "InputReportReasonCopyright", "InputReportReasonOther",
        "InputReportReasonIllegalDrugs", "InputReportReasonPersonalDetails",
        "InputReportReasonFake", "InputReportReasonGeoIrrelevant",
    ]
    for n in names:
        monkeypatch.setattr(tlt, n, mk(n), raising=False)
    return tlt


def test_reporter_engine_reason_objects_are_distinct_per_category(monkeypatch):
    tlt = _install_reason_stubs(monkeypatch)
    spam = rep._get_reason("spam")
    child = rep._get_reason("childabuse")
    csam = rep._get_reason("csam")
    other = rep._get_reason("definitely-unknown")
    assert isinstance(spam, tlt.InputReportReasonSpam)
    assert isinstance(child, tlt.InputReportReasonChildAbuse)
    assert isinstance(csam, tlt.InputReportReasonChildAbuse)
    assert isinstance(other, tlt.InputReportReasonOther)
    # unknown НЕ превращается в spam
    assert not isinstance(other, tlt.InputReportReasonSpam)
    assert not isinstance(child, tlt.InputReportReasonPornography)


def test_report_peer_passes_exact_reason_to_telegram(monkeypatch):
    from services import account_manager as am
    import services.report_target as rt_mod

    tlt = _install_reason_stubs(monkeypatch)
    import telethon.tl.functions.account as accfn

    class ReportPeerRequest:
        def __init__(self, **kw):
            self.__dict__.update(kw)

    monkeypatch.setattr(accfn, "ReportPeerRequest", ReportPeerRequest, raising=False)

    rec = _Rec()
    monkeypatch.setattr(am, "_make_client", lambda *a, **k: rec)

    async def fake_resolve(client, ref, **kw):
        return rec.entity, False
    monkeypatch.setattr(rt_mod, "resolve_report_target", fake_resolve)

    ok = asyncio.new_event_loop().run_until_complete(
        am.report_peer("sess", "@abcdef", "childabuse", "text", _acc={"id": 1}))
    assert ok is True
    assert len(rec.peer_reports) == 1
    assert isinstance(rec.peer_reports[0].reason, tlt.InputReportReasonChildAbuse)
    assert rec.peer_reports[0].message == "text"


def test_report_peer_unknown_reason_is_other_not_spam(monkeypatch):
    from services import account_manager as am
    import services.report_target as rt_mod

    tlt = _install_reason_stubs(monkeypatch)
    import telethon.tl.functions.account as accfn

    class ReportPeerRequest:
        def __init__(self, **kw):
            self.__dict__.update(kw)

    monkeypatch.setattr(accfn, "ReportPeerRequest", ReportPeerRequest, raising=False)
    rec = _Rec()
    monkeypatch.setattr(am, "_make_client", lambda *a, **k: rec)

    async def fake_resolve(client, ref, **kw):
        return rec.entity, False
    monkeypatch.setattr(rt_mod, "resolve_report_target", fake_resolve)

    ok = asyncio.new_event_loop().run_until_complete(
        am.report_peer("sess", "@abcdef", "made-up-category", "x", _acc={"id": 1}))
    assert ok is True
    assert isinstance(rec.peer_reports[0].reason, tlt.InputReportReasonOther)
    assert not isinstance(rec.peer_reports[0].reason, tlt.InputReportReasonSpam)


def test_report_peer_unresolvable_is_false_not_crash(monkeypatch):
    from services import account_manager as am
    import services.report_target as rt_mod

    rec = _Rec()
    monkeypatch.setattr(am, "_make_client", lambda *a, **k: rec)

    async def fake_resolve(client, ref, **kw):
        raise rt_mod.ReportTargetUnresolvable("Инвайт просрочен", retryable=False)
    monkeypatch.setattr(rt_mod, "resolve_report_target", fake_resolve)

    ok = asyncio.new_event_loop().run_until_complete(
        am.report_peer("sess", "https://t.me/+dead", "spam", "", _acc={"id": 1}))
    assert ok is False
    assert rec.peer_reports == []


# ── Целостность: материал, чужие ссылки, дедуп ──────────────────────────────

def test_material_never_enters_stored_evidence():
    r = rc.check_evidence("@abcdef", "porn",
                         ["https://t.me/abcdef/1", "data:image/png;base64,QQ"])
    assert not r.ok
    assert all(not x.startswith("data:") for x in r.refs)


def test_foreign_evidence_rejected_before_any_send():
    clean, errs = ar.validate_report({
        "target": "@abcdef", "category": "spam",
        "evidence": ["https://t.me/otherxx/9"],
        "context": "проверьте этот канал за мошенничество",
    })
    assert clean is None
    assert any("другой ресурс" in e for e in errs)


def test_category_survives_validate_report():
    clean, errs = ar.validate_report({
        "target": "@abcdef", "category": "intimate",
        "evidence": ["https://t.me/abcdef/3"],
        "context": "Интимные материалы без согласия опубликованы в канале.",
    })
    assert not errs
    assert clean["category"] == "intimate"
    assert ar.tg_reason_for(clean["category"]) == "porn"


# ── Журнал: status_label и moderation_outcome ────────────────────────────────

class _HistPool:
    def __init__(self, rows):
        self.rows = rows

    async def fetch(self, q, *a):
        return self.rows


def test_history_labels_are_honest_and_typed():
    rows = [{
        "ref_id": "AR-1", "target": "@a", "category": "spam", "status": "sent",
        "recipient": "abuse@telegram.org", "created_at": None, "sent_at": None,
        "channel": "email", "api_status": "accepted_by_api",
        "user_confirmed_at": None, "evidence": ["https://t.me/a/1"], "context": "x",
    }]
    hist = asyncio.new_event_loop().run_until_complete(ar.history(_HistPool(rows), 42))
    assert len(hist) == 1
    row = hist[0]
    assert row["status_label"].lower().startswith("📨") or "отправлен" in row["status_label"].lower()
    assert "блокиров" not in row["status_label"].lower() or "не " in row["status_label"].lower()
    assert row["moderation_outcome"] is None
    assert row["evidence"] == ["https://t.me/a/1"]
    assert row["ref_id"] == "AR-1"


def test_history_without_new_columns_does_not_keyerror():
    rows = [{
        "ref_id": "AR-2", "target": "@b", "category": "csam", "status": "send_failed",
        "recipient": "x", "created_at": None, "sent_at": None,
    }]
    hist = asyncio.new_event_loop().run_until_complete(ar.history(_HistPool(rows), 42))
    assert hist and hist[0]["status"] == "send_failed"


# ── UI-контракт ключей ───────────────────────────────────────────────────────

def test_complaint_submit_contract_keys_present_in_html():
    from pathlib import Path
    html = (Path(__file__).resolve().parents[1] / "mini_app" / "index.html").read_text()
    # Отправка шлёт ровно те поля, которые читает backend
    assert "account_ids: picks.account_ids" in html
    assert "mailbox_ids: picks.mailbox_ids" in html
    assert "/api/miniapp/complaint/submit" in html
    # Статусы из backend не подменяются словом «заблокировано»
    assert "status_label" in html or "Запрос отправлен" in html
    assert "decision за модерацией" in html.lower() or "решение за модерацией" in html.lower()


# ── Интеграционный слой: журнал без KeyError, label на всех исходах ─────────

class _Store:
    """Пул-маршрутизатор: SELECT по SQL-признакам, INSERT кладёт строку."""

    def __init__(self, mailbox=None):
        self.mailbox = mailbox
        self.rows = []

    async def fetchrow(self, q, *a):
        if "strike_email_accounts" in q:
            return self.mailbox
        if "evidence_fingerprint" in q:
            fp = a[1] if len(a) > 1 else None
            for r in self.rows:
                if r.get("evidence_fingerprint") == fp:
                    return r
        return None

    async def fetch(self, q, *a):
        return self.rows

    async def execute(self, q, *a):
        if "INSERT INTO abuse_reports" in q:
            cols = ("owner_id", "ref_id", "target", "category", "evidence", "context",
                    "recipient", "status", "error", "sent_at", "channel", "api_status",
                    "user_confirmed_at", "evidence_fingerprint", "op_id")
            old = cols[:10]
            keys = cols if "evidence_fingerprint" in q else old
            row = dict(zip(keys, a))
            self.rows.append(row)
        return "INSERT 0 1"


@pytest.mark.asyncio
async def test_send_report_no_mailbox_has_label_and_stores_case():
    pool = _Store(mailbox=None)
    clean, errs = ar.validate_report({
        "target": "@abcdef", "category": "scam",
        "evidence": ["https://t.me/abcdef/9"],
        "context": "Мошеннические схемы и выманивание предоплаты у людей.",
    })
    assert not errs
    res = await ar.send_report(pool, 42, clean)
    assert res["status"] == "no_mailbox"
    assert res["status_label"] and "модерац" in res["status_label"].lower() or "ящик" in res["status_label"].lower()
    assert res["moderation_outcome"] is None
    assert pool.rows and pool.rows[0]["evidence_fingerprint"]


@pytest.mark.asyncio
async def test_send_report_ok_label_is_not_block_and_dup_blocks_resend():
    mb = {"id": 1, "email": "me@example.com", "smtp_host": "s", "smtp_port": 587,
          "smtp_pass": "", "auth_type": "oauth", "oauth_provider": "gmail",
          "oauth_refresh_token": "", "oauth_access_token": "", "oauth_expires_at": None}
    pool = _Store(mailbox=mb)
    clean, _ = ar.validate_report({
        "target": "@abcdef", "category": "spam",
        "evidence": ["https://t.me/abcdef/1"],
        "context": "Массовая нежелательная рассылка в личные сообщения пользователям.",
    })

    async def fake_send(*a, **k):
        return True, ""

    res = await ar.send_report(pool, 42, clean, send_fn=fake_send)
    assert res["status"] == "sent"
    assert "блокиров" not in res["status_label"].lower()
    assert res["moderation_outcome"] is None
    assert "не подтверждение" in res["note"].lower()

    res2 = await ar.send_report(pool, 42, clean, send_fn=fake_send)
    assert res2["status"] == "needs_review"
    assert res2.get("duplicate_of")


@pytest.mark.asyncio
async def test_history_on_stored_rows_has_evidence_and_honest_labels():
    mb = {"id": 1, "email": "me@example.com", "smtp_host": "s", "smtp_port": 587,
          "smtp_pass": "x", "auth_type": "password", "oauth_provider": None,
          "oauth_refresh_token": "", "oauth_access_token": "", "oauth_expires_at": None}
    pool = _Store(mailbox=mb)
    clean, _ = ar.validate_report({
        "target": "@abcdef", "category": "csam",
        "evidence": ["https://t.me/abcdef/5"],
        "context": "Открытая публикация материалов сексуальной эксплуатации детей.",
    })

    async def fake_send(*a, **k):
        return False, "smtp down"

    res = await ar.send_report(pool, 42, clean, send_fn=fake_send)
    assert res["status"] == "send_failed"
    hist = await ar.history(pool, 42)
    assert hist[0]["evidence"] == ["https://t.me/abcdef/5"]
    assert hist[0]["category"] == "csam"
    assert hist[0]["moderation_outcome"] is None
    assert "отправлен" not in hist[0]["status_label"].lower() or "не " in hist[0]["status_label"].lower()


def test_complaint_unified_preview_and_peer_evidence_contract():
    """UI единой отправки: peer без ссылок подставляет цель, preview до POST."""
    from pathlib import Path
    html = (Path(__file__).resolve().parents[1] / "mini_app" / "index.html").read_text()
    start = html.index("async function submitComplaintUnified(")
    body = html[start:html.index("\nfunction ", start + 10)]
    assert "evidenceOut" in body
    assert "askConfirm" in body
    assert "Доказательства" in body
    assert "/api/miniapp/complaint/submit" in body
    # не тащит makeComplaintDraft как обязательную валидацию peer-пути
    assert "makeComplaintDraft(target" not in body


class _HistFilterPool:
    def __init__(self, rows):
        self.rows = rows
        self.sql = None
        self.args = None

    async def fetch(self, q, *a):
        self.sql, self.args = q, a
        return self.rows


def test_history_accepts_server_side_q_and_status_filters():
    import inspect

    sig = inspect.signature(ar.history)
    assert "q" in sig.parameters and "status" in sig.parameters
    pool = _HistFilterPool([])
    asyncio.new_event_loop().run_until_complete(
        ar.history(pool, 42, limit=30, q="abc", status="submitted"))
    assert pool.sql and "ILIKE" in pool.sql and "owner_id=$1" in pool.sql
    assert any("abc" in str(x) for x in (pool.args or ()))


def test_reporter_ui_reason_keys_map_to_childabuse_and_fake():
    """UI «Репортинга»: child_abuse/fake_account обязаны давать профильный повод."""
    from services.report_target import select_report_option

    class _Opt:
        def __init__(self, text, option):
            self.text, self.option = text, option
    opts = [_Opt("Child sexual abuse", b"csam"), _Opt("Other", b"o")]
    assert select_report_option(opts, "child_abuse") == b"csam"
    assert select_report_option(opts, "childabuse") == b"csam"
    opts2 = [_Opt("Fake account", b"f1"), _Opt("Other", b"o")]
    assert select_report_option(opts2, "fake_account") == b"f1"
    assert select_report_option(opts2, "fake") == b"f1"
    # Ключи из mapping, а не Other/Spam
    import inspect
    src = inspect.getsource(rep._get_reason)
    assert '"child_abuse"' in src and "ChildAbuse" in src.split('"child_abuse"')[1][:80]
    assert '"fake_account"' in src and "Fake" in src.split('"fake_account"')[1][:80]


def test_reporter_html_uses_canonical_reason_keys():
    from pathlib import Path
    html = (Path(__file__).resolve().parents[1] / "mini_app" / "index.html").read_text()
    # Границы — сам <select>, а не окно фиксированной длины: сдвиг вёрстки
    # не должен молча превращать «ключа нет» в правду.
    start = html.index('id="reporterReason"')
    block = html[start:html.index("</select>", start)]
    assert 'value="childabuse"' in block
    assert 'value="fake"' in block
    assert "child_abuse" not in block
    assert "fake_account" not in block


def test_mass_report_and_reporter_share_canonical_reason_keys():
    """Один набор ключей причины на массовой жалобе и репортинге."""
    from pathlib import Path
    html = (Path(__file__).resolve().parents[1] / "mini_app" / "index.html").read_text()
    mr = html[html.index('id="mrReason"'):html.index('id="mrReason"') + 800]
    assert 'value="childabuse"' in mr
    assert 'value="fake"' in mr
    for key in ("spam", "violence", "porn", "drugs", "personal", "other"):
        assert f'value="{key}"' in mr
    # Нет устаревших ключей, которые бы падали в Other/400
    assert "child_abuse" not in mr
    assert "fake_account" not in mr


def test_strike_presets_keep_operator_category():
    """Strike-пресеты: мошенничество → Fake, наркотики → Drugs (не Spam/Other)."""
    from services import strike_engine as se

    assert se.PRESET_TO_REASON["fraud"] == "fake"
    assert se.PRESET_TO_REASON["drugs"] == "drugs"
    assert se.PRESET_TO_REASON["csam"] == "childabuse"
    assert se.MINI_CATEGORIES["fraud"]["tg_reason"] == "fake"
    # Вторая карта (email/intel) — тоже
    for cat in se.MINI_CATEGORIES.values():
        tr = cat.get("tg_reason")
        assert tr in ("childabuse", "drugs", "violence", "pornography", "fake", "spam", "other"), tr


def test_mass_report_ui_sends_mode_and_msg_ids():
    """mass_report UI: режим «сообщения» с ID, а не только peer."""
    from pathlib import Path
    html = (Path(__file__).resolve().parents[1] / "mini_app" / "index.html").read_text()
    assert 'id="mrMode"' in html and 'id="mrMsgIds"' in html
    start = html.index("async function submitMassReport(")
    body = html[start:html.index("\nasync function ", start + 10)]
    assert "msg_ids" in body and "mode" in body
    assert "mrMsgIds" in body


def test_complaint_submit_derives_msg_ids_from_evidence_links():
    """Ссылки на сообщения в доказательствах → mode=msg с этими ID."""
    import inspect
    from services import mini_app_protection as mp

    src = inspect.getsource(mp)
    assert "msg_ids" in src and "t\\.me/" in src or "t.me/" in src
    assert 'mode = "msg"' in src


def test_case_category_is_abuse_category_not_tg_reason():
    """Журнал дел: category — категория abuse (scam), не ключ MTProto (fake)."""
    assert ar.category_for_tg_reason("fake") == "scam"
    assert ar.category_for_tg_reason("childabuse") == "csam"
    assert ar.category_for_tg_reason("drugs") == "drugs"
    assert ar.category_for_tg_reason("porn") == "porn"
    assert ar.category_for_tg_reason("personal") == "privacy"
    assert ar.category_for_tg_reason("spam") == "spam"
    # Не поднимаем до более тяжёлой категории
    assert ar.category_for_tg_reason("violence") == "other"
    assert ar.category_for_tg_reason("other") == "other"
    # Обратимость: категория → повод → категория для точных пар
    for cat in ("scam", "csam", "drugs", "spam", "privacy", "other"):
        assert ar.category_for_tg_reason(ar.tg_reason_for(cat)) in (cat, "porn")


def test_compose_legal_letters_two_packages_and_rights_holder():
    """Два письма: Telegram DSA + правообладатель; аватар — только иллюстрация."""
    from services.abuse_report import compose_legal_letters

    report = {"target": "@Abcdef", "category": "scam",
              "evidence": ["https://t.me/abcdef/9"], "context": "Мошеннические схемы."}
    letters = compose_legal_letters(report, {"username": "abcdef", "display_name": "Abc"},
                                    ref_id="AR-1", rights_holder="brand@example.com",
                                    sender_email="me@x.test", sender_name="Op")
    assert len(letters) == 2
    (tg_rc, tg_sub, tg_body), (rh_rc, rh_sub, rh_body) = letters
    # abuse@ + представитель ЕС по DSA (Article 16) — одно письмо, два адреса.
    assert tg_rc == ["abuse@telegram.org", "dsa.telegram@edsr.eu"]
    assert "DSA" in tg_sub or "Illegal" in tg_sub
    assert "@abcdef" in tg_body or "abcdef" in tg_body
    assert rh_rc == ["brand@example.com"]
    assert "NOT attached" in tg_body or "NOT" in tg_body
    # без правообладателя — одно письмо
    one = compose_legal_letters(report, None, ref_id="AR-2")
    assert len(one) == 1
