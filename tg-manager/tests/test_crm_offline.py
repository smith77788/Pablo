"""Мост из офлайна (В10): QR для кассы ведёт на бота-продавца с меткой."""
from pathlib import Path

from services import crm_offline as co


def test_link():
    assert co.link("@shop_bot") == "https://t.me/shop_bot?start=shop"
    assert co.link("bad name") is None and co.link(None) is None


def test_qr_png_is_png():
    data = co.qr_png("https://t.me/shop_bot?start=shop")
    assert data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) > 200


def test_caption_names_bot_and_source_line():
    t = co.caption("shop_bot", "https://t.me/shop_bot?start=shop")
    assert "@shop_bot" in t and "https://t.me/shop_bot?start=shop" in t and co.LINK_NAME in t


def test_sql_scoped_and_idempotent():
    assert "added_by = $1" in co._BOTS_SQL and "deleted_at IS NULL" in co._BOTS_SQL
    assert "ON CONFLICT (bot_id, start_param) DO NOTHING" in co._LINK_SQL


def test_command_wired():
    src = (Path(co.__file__).parents[1] / "bot/handlers/crm_plan.py").read_text()
    assert 'Command("qr")' in src and "crm_offline.prepare" in src and '"crmqr:again"' in src
