"""Регрессия: пауза, возобновление и «запустить сейчас» в мини-аппе отвечали
кодом статуса: «нельзя приостановить в статусе «done»». Тот же отказ в боте
(services/op_owner_controls) звучит «она завершена». Одно действие — два
разных ответа, и в мини-аппе английское слово вместо статуса.

Теперь ручки мини-аппа называют статус той же подписью, что бот
(op_status.label).
"""
from __future__ import annotations

import re
from pathlib import Path

from services import op_status

SRC = (Path(__file__).resolve().parent.parent / "services" / "mini_app_operations.py").read_text(
    encoding="utf-8")


def test_status_code_is_never_quoted_raw_in_a_refusal():
    raw = re.findall(r'_err\(f"[^"]*\{cur\}[^"]*"', SRC)
    assert not raw, f"отказ показывает владельцу код статуса как есть: {raw}"


def test_refusals_use_the_same_labels_as_the_bot():
    for verb in ("приостановить", "не на паузе", "запустить сейчас"):
        assert re.search(rf'_err\(f"[^"]*{verb}[^"]*op_status\.label\(cur\)', SRC), verb
    assert op_status.label("done") == "завершена"
