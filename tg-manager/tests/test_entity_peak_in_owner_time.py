"""Пик активности канала в разборе объекта — по часам владельца.

Разбор писал «Пик активности: 14:00 UTC» и «Часы публикаций (UTC)». Владелец в
Киеве ставил пост на 14:00 своих часов, на два-три часа раньше пика."""
from zoneinfo import ZoneInfo

from services import entity_analyzer as ea
from services import owner_time


def _data():
    return {"entity_type": "channel", "hour_dist": {"14": 9, "9": 3}, "peak_hour": 14}


def test_peak_in_owner_zone_inside_an_update():
    tok = owner_time.set_zone(ZoneInfo("Asia/Kolkata"))
    try:
        text = ea.format_content(_data())
    finally:
        owner_time.reset_zone(tok)
    assert "19:30" in text and "14:30" in text
    assert "UTC" not in text


def test_without_owner_zone_the_hour_says_utc():
    text = ea.format_content(_data())
    assert "14:00 UTC" in text and "(UTC)" in text


def test_background_report_sets_owner_zone():
    src = open("services/op_drivers/intel.py", encoding="utf-8").read()
    i = src.index("pages = _w._entity_report_pages(_ea, data)")
    assert "owner_time" in src[i - 300:i] and "reset_zone" in src[i:i + 120]
