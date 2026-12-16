"""Лог сохраняет трассировку и не пропускает секреты ни в одном поле.

Дефекты (services/logger.py, services/secret_masking.py):
  * форматтер не печатал трассировку вовсе: каждый `log.exception(...)` в
    продукте (их тысячи) оставлял в логе одну строку без стека — ни места
    падения, ни цепочки вызовов;
  * в JSON-режиме поля `extra` уходили в лог без маскировки;
  * маскировка не знала ключей ИИ-провайдеров (`sk-ant-…`, `sk-or-v1-…`,
    `sk-proj-…`), заголовка `Bearer <токен>` и токена сессии мини-аппа.
"""
from __future__ import annotations

import json
import logging
import sys

from services.logger import _StructuredFormatter
from services.secret_masking import redact_secrets

BOT = "1234567890:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw"
ANTHROPIC = "sk-ant-api03-" + "Q" * 80
OPENROUTER = "sk-or-v1-" + "a1" * 32
OPENAI = "sk-proj-" + "Z9" * 40
MINIAPP = "42:1765843200:Ab_cd-1:w1765846800:0123456789abcdef01234567"


def _record_with_exception(msg="op failed", args=(), extra=None):
    def deep():
        raise RuntimeError(f"getMe refused token {BOT}")
    try:
        deep()
    except RuntimeError:
        exc = sys.exc_info()
    rec = logging.LogRecord("svc.test", logging.ERROR, __file__, 1, msg, args, exc)
    for k, v in (extra or {}).items():
        setattr(rec, k, v)
    return rec


def test_text_log_keeps_the_traceback_and_scrubs_it():
    out = _StructuredFormatter(use_json=False).format(_record_with_exception())
    assert "Traceback (most recent call last)" in out
    assert "in deep" in out, "место падения потеряно"
    assert BOT not in out and "1234567890:***" in out


def test_json_log_keeps_the_traceback_and_scrubs_it():
    out = json.loads(_StructuredFormatter(use_json=True).format(_record_with_exception()))
    assert "in deep" in out["trace"]
    assert BOT not in out["trace"]


def test_json_extra_fields_are_scrubbed():
    rec = _record_with_exception(extra={"auth": f"Bearer {MINIAPP}", "nested": {"k": ANTHROPIC},
                                        "count": 3})
    raw = _StructuredFormatter(use_json=True).format(rec)
    assert MINIAPP not in raw and ANTHROPIC not in raw
    assert json.loads(raw)["extra"]["count"] == 3


def test_ai_keys_bearer_and_miniapp_tokens_are_masked():
    for secret in (ANTHROPIC, OPENROUTER, OPENAI, MINIAPP):
        assert secret not in redact_secrets(f"ошибка запроса: ключ {secret} отклонён"), secret
    assert redact_secrets(f"Authorization: Bearer {OPENAI[:30]}xyz") == "Authorization: Bearer ***"


def test_ordinary_text_is_untouched():
    for text in ("Аккаунт 42 не найден", "операция 17:00:05 завершена",
                 "skill-based ranking", "время 12:30:45"):
        assert redact_secrets(text) == text
