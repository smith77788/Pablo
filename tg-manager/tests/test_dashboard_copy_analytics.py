"""Дашборд, вкладка «Аналитика»: кнопка «Скопировать сводку». Экран показывал
подписчиков, каналы, посты, рост, здоровье и топ каналов, но вынести эти цифры
в отчёт или чат можно было только переписав вручную. Теперь одна кнопка собирает
ту же сводку текстом из последнего ответа (_UD_ANALYTICS) и кладёт в буфер —
как «📋 Отчёт» в воронке сделок.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DS = (ROOT / "mini_app/screens/dashboard.js").read_text(encoding="utf-8")


def _fn(name):
    m = re.search(r"\n(?:async )?function " + name + r"\([\s\S]*?\n}\n", DS)
    assert m, name
    return m.group(0)


def test_analytics_render_has_copy_button_and_stores_data():
    render = _fn("_udRenderAnalytics")
    assert 'onclick="udCopyAnalytics()"' in render
    assert "Скопировать сводку" in render
    load = _fn("_udLoad")
    # сводка собирается из того же ответа, что на экране
    assert "_UD_ANALYTICS = d" in load


def test_copy_uses_clipboard_and_text_covers_key_numbers():
    copy = _fn("udCopyAnalytics")
    assert "copyToClipboard(" in copy
    assert "udAnalyticsText(" in copy
    text = _fn("udAnalyticsText")
    for token in ("total_subscribers", "total_channels", "total_posts", "total_accounts", "top_channels"):
        assert token in text
