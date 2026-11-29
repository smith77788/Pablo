"""Пресеты времени в остальных формах планирования. Общий помощник dtQuick уже
заполняет любое поле datetime-local; форма массовой публикации (mpSchedule) давно
имела свои пресеты, а «Запланировать рассылку» (schDate) и «Запустить позже» в
универсальной отправке (ucWhen) оставались с голым полем. Теперь под обоими —
те же чипы, что в рассылке бота, через тот же dtQuick.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "mini_app/index.html").read_text(encoding="utf-8")


def test_schedule_broadcast_form_has_presets():
    for kind in ("'h1'", "'eve'", "'tom'", "'week'"):
        assert "dtQuick('schDate'," + kind + ")" in HTML


def test_universal_send_later_has_presets():
    for kind in ("'h1'", "'eve'", "'tom'", "'week'"):
        assert "dtQuick('ucWhen'," + kind + ")" in HTML
