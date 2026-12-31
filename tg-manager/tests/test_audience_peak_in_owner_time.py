"""Пик активности аудитории — по часам владельца, а не голым UTC.

В базе часы пика лежат в UTC. Мини-апп показывал «Пик активности: 14:00» без
пометки, а совет писал «14:00 UTC»: владелец в Киеве ставил пост на 14:00 своих
часов, на два часа раньше пика."""
from zoneinfo import ZoneInfo

from services.audience_dna import AudienceDNA, generate_recommendations, local_hours
from tests.miniapp_source import api_function, js_function

KYIV = ZoneInfo("Europe/Kyiv")


def _dna():
    return AudienceDNA(bot_id=1, owner_id=7, peak_hours=[14, 9], peak_days=["вторник"],
                       best_content_types=["photo"])


def test_hours_move_to_owner_zone():
    got = local_hours([14, 23], KYIV)
    assert len(got) == 2 and got[0] in ("16:00", "17:00") and got[1] in ("01:00", "02:00")
    assert local_hours([14, 5], ZoneInfo("Asia/Kolkata")) == ["19:30", "10:30"]
    assert local_hours([14]) == ["14:00"]
    assert local_hours(None, KYIV) == [] and local_hours(["x"], KYIV) == []


def test_advice_uses_owner_hours():
    recs = " ".join(generate_recommendations(_dna(), zone=KYIV))
    assert "UTC" not in recs
    assert ("16:00" in recs) or ("17:00" in recs)
    bare = " ".join(generate_recommendations(_dna()))
    assert "14:00 UTC" in bare


def test_screens_read_owner_hours():
    assert '"peak_local"' in api_function("audience_dna_list")
    for name in ("audience_dna_profile", "audience_dna_compute"):
        body = api_function(name)
        assert '"peak_local"' in body and "generate_recommendations(dna, zone=zone)" in body
    assert "d.peak_local" in js_function("_renderDnaProfile")
    assert "local||" in js_function("dnaBcastAtPeak")
