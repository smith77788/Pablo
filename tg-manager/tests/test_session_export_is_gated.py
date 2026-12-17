"""Экспорт строки сессии: одна дверь, обязательный код, журнал каждой попытки.

Готовая строка сессии — полный вход в Telegram-аккаунт клиента. Раньше бот
отдавал Pyrogram JSON с ключом авторизации без кода и без журнала, а мини-апп
спрашивал код, только если владелец сам его поставил.
"""
from __future__ import annotations

import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _src(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


def _export_branch() -> str:
    src = _src("services/mini_app_accounts.py")
    seg = src[src.index('elif act == "export_session":'):]
    return seg[:seg.index('elif act == "reauth":')]


def test_bot_no_longer_exports_sessions():
    src = _src("bot/handlers/accounts.py")
    assert "session_export" not in src, "бот снова собирает файл сессии"
    assert "Экспорт JSON" not in src, "кнопка экспорта вернулась в бот"
    handler = src[src.index("async def cb_acc_export_json("):]
    handler = handler[:handler.index("\n\n\n")]
    assert "answer_document" not in handler and "session_str" not in handler


def test_mini_app_export_requires_configured_pin():
    seg = _export_branch()
    assert "owner_guard.has_pin(" in seg and "need_pin_setup" in seg
    assert "require_owner_pin(request, pool, uid, mandatory=True)" in seg
    assert seg.index("has_pin(") < seg.index("decrypt_token(")
    assert seg.index("mandatory=True") < seg.index("decrypt_token(")


def test_every_attempt_is_audited_and_success_requires_the_record():
    seg = _export_branch()
    assert '"session_export"' in seg
    assert seg.count('_audit("denied"') == 2, "отказы тоже пишутся в журнал"
    assert '_audit("success", required=True)' in seg
    # Сессия уходит только после записи в журнал.
    assert seg.index('_audit("success"') < seg.index('"session": sess')
    assert "alert_owner_drain(" in seg


def test_undecryptable_session_is_not_returned_as_ciphertext():
    seg = _export_branch()
    assert "sess.startswith(_MARKER)" in seg
