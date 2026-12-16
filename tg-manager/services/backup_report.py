"""Ответ админу на /backup: только то, что подтверждено.

Вынесено из bot/handlers/admin.py (хендлер заморожен по размеру,
deploy/scripts/code_quality_gate.py). Копия в Telegram считается принятой,
только если отправлены все части; копия в S3 — только по явному успеху.
Текст ошибки хранилища наружу не выводится.
"""
from __future__ import annotations


def backup_report_text(res: dict) -> str:
    parts = res.get("parts")
    telegram_confirmed = res.get("ok") is True and type(parts) is int and parts > 0
    s3_confirmed = res.get("ok") is True and bool(res.get("s3"))
    if not (telegram_confirmed or s3_confirmed):
        return "❌ Ни одна копия не подтверждена. Проверьте журнал резервного копирования."
    text = f"🗄 Бэкап: {res['size'] / (1024*1024):.1f} МБ.\n"
    text += (f"Telegram: приняты все части ({parts})." if telegram_confirmed
             else "Telegram: доставка не подтверждена.")
    if s3_confirmed:
        text += "\nS3: копия подтверждена."
    elif res.get("s3_error"):
        text += "\nS3: копия не подтверждена."
    return text
