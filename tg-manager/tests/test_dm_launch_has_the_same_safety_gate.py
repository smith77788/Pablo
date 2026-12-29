"""Регрессия: запуск DM-кампании из мини-аппа обходил предохранитель бота.

Бот перед запуском спрашивает infra_orchestrator.is_ready_for_op (риск бана,
живые аккаунты) и не запускает, если небезопасно. Мини-апп этого не делал:
ту же кампанию можно было запустить кнопкой в мини-аппе под высоким риском.
Бот же показывал при сбое сырой текст исключения и не ставил started_at.
"""
from __future__ import annotations

from pathlib import Path

from tests.miniapp_source import api_function

ROOT = Path(__file__).resolve().parent.parent


def test_app_launch_asks_the_safety_gate_before_submitting():
    body = api_function("dm_campaign_launch")
    gate = body.find("is_ready_for_op(pool, uid")
    submit = body.find("_obus.submit(")
    assert gate != -1, "мини-апп запускает кампанию без предохранителя"
    assert gate < submit, "предохранитель должен стоять до постановки в очередь"


def test_bot_launch_speaks_plainly_and_records_the_start():
    bot = (ROOT / "bot/handlers/dm_campaigns.py").read_text(encoding="utf-8")
    assert "html.escape(str(exc)" not in bot, "бот показывает сырой текст исключения"
    assert "SET status='running', started_at=now() WHERE id=$1" in bot
