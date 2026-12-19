"""Почему проигрываем: долго ждали ответа и неделя тишины, без ИИ."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from services import crm_lost_review as L
from services import crm_weekly

LOST = datetime(2026, 12, 18, 12, tzinfo=timezone.utc)


def _m(d, hours_before, src="relay"):
    return {"direction": d, "at": (LOST - timedelta(hours=hours_before)).isoformat(), "source": src}


def test_facts():
    quick = [_m("in", 100, "vault"), _m("out", 99.9, "vault")]
    assert L.facts(quick, LOST, 15) == {"slow": False, "silent": False}
    slow = [_m("in", 100), _m("out", 90)]
    assert L.facts(slow, LOST, 15)["slow"]
    unanswered = [_m("out", 100), _m("in", 50)]
    assert L.facts(unanswered, LOST, 15) == {"slow": True, "silent": False}
    silent = [_m("in", 300), _m("out", 299.9)]
    assert L.facts(silent, LOST, 15) == {"slow": False, "silent": True}
    # Чужие источники и сообщения после проигрыша не в счёт.
    assert L.facts([_m("in", 100, "fleet"), _m("in", -5)], LOST, 15) == {"slow": False, "silent": False}


def test_line_and_digest():
    assert L.line(5, 3, 2) == "🔍 Почему проигрываем: долго ждали ответа — 3 из 5, неделю им никто не писал — 2 из 5"
    assert L.line(5, 0, 0) is None and L.line(0, 0, 0) is None
    assert "🔍 x" in crm_weekly.digest_text({"lost_review": "🔍 x"})
