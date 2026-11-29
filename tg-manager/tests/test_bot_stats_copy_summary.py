"""Статистика бота: кнопка «Скопировать сводку». Экран показывает аудиторию,
рост, рассылки, диалоги и воронки, но вынести эти цифры в отчёт или переслать
можно было только переписав с экрана. Теперь одна кнопка собирает ту же сводку
текстом из последнего ответа (window._bstatsLast) и кладёт в буфер — как
«Скопировать сводку» в дашборде.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BD = (ROOT / "mini_app/screens/bot_detail.js").read_text(encoding="utf-8")


def _fn(name):
    m = re.search(r"\n(?:async )?function " + name + r"\([\s\S]*?\n}\n", BD)
    assert m, name
    return m.group(0)


def test_stats_screen_has_copy_button_and_stores_data():
    body = _fn("openBotStats")
    assert 'onclick="botStatsCopy()"' in body
    assert "Скопировать сводку" in body
    assert "window._bstatsLast = d" in body


def test_copy_uses_clipboard_and_text_covers_key_numbers():
    copy = _fn("botStatsCopy")
    assert "copyToClipboard(" in copy
    assert "botStatsText(" in copy
    text = _fn("botStatsText")
    for token in ("aud_total", "aud_week", "broadcasts_total", "relay_sessions", "active_funnels"):
        assert token in text
