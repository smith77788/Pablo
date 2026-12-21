"""Сарафан с открытой меткой: личная ссылка в просьбе об отзыве и строка сводки."""
from pathlib import Path

from services import crm_word_of_mouth as wm


def test_friend_link():
    assert wm.friend_link("@shop_bot", 12345) == "https://t.me/shop_bot?start=ref12345"
    assert wm.friend_link("bad name", 1) is None
    assert wm.friend_link("shop_bot", None) is None
    assert wm.friend_link("shop_bot", -5) is None


def test_line():
    people = [{"ref": 1, "people": 3, "buyers": 1, "name": "Анна"},
              {"ref": 2, "people": 1, "buyers": 1, "name": None}]
    money = [{"currency": "UAH", "cents": 340_000}]
    t = wm.line(people, money)
    assert t.startswith("🗣 Сарафан за месяц: по ссылкам клиентов пришли 4 человека")
    assert "заказали 2 на 3 400 UAH" in t and "по ссылке клиента: Анна (3)" in t


def test_line_quiet_and_small():
    assert wm.line([], []) is None
    assert wm.line([{"people": 0, "buyers": 0}], []) is None
    t = wm.line([{"people": 1, "buyers": 0, "name": "<b>"}], [])
    assert t == "🗣 Сарафан за месяц: по ссылкам клиентов пришёл 1 человек."


def test_review_draft_carries_link():
    from services.crm_aftercare import draft
    plain = draft("review", "Анна")
    assert "ссылка" not in plain
    t = draft("review", "Анна", "https://t.me/shop_bot?start=ref5")
    assert t.startswith(plain) and t.endswith("вот ссылка: https://t.me/shop_bot?start=ref5")
    assert "ссылка" not in draft("check", "Анна", "https://t.me/x_bot?start=ref5")


def test_sql_and_wiring():
    assert "b.added_by = $1" in wm.PEOPLE_SQL and "status <> 'cancelled'" in wm.PEOPLE_SQL
    assert "o.created_at >= r.created_at" in wm.MONEY_SQL
    root = Path(wm.__file__).parents[1]
    assert "crm_word_of_mouth" in (root / "services/crm_weekly.py").read_text()
    assert "crm_word_of_mouth" in (root / "services/crm_aftercare.py").read_text()
    assert 'after.get("link")' in (root / "services/crm_next_step.py").read_text()
    from services.crm_weekly import digest_text
    assert "🗣 Сарафан" in digest_text({"word_of_mouth": "🗣 Сарафан за месяц: 1"})
