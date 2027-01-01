"""Инструкции по нишам на сайте: правдивые, со ссылкой в бота и своей меткой.

services/guide_pages — бесплатный источник людей из поиска для агента Infragram.
"""
from __future__ import annotations

import re

import pytest

from services import guide_pages as gp
from services import platform_acquisition as pacq


@pytest.mark.parametrize("slug", list(gp.GUIDES))
def test_every_guide_links_to_the_bot_with_its_own_tag(slug, monkeypatch):
    monkeypatch.setenv("TRIAL_DAYS", "7")
    page = gp.render_guide(slug, "https://infragram.example")
    link = gp.bot_link(slug)
    assert link in page.replace("&amp;", "&")
    param = link.split("start=", 1)[1]
    assert pacq.split_source(param) == ("", gp.source_of(slug))
    assert pacq.source_kind(gp.source_of(slug)) == "страница сайта"
    assert '<html lang="ru">' in page and "<script" not in page
    assert f'href="https://infragram.example/guides/{slug}"' in page


def test_niche_page_says_what_the_manager_really_asks():
    from services.sales_niche import NICHES
    page = gp.render_guide("services")
    assert "Желаемые дата и время" in page
    assert "подтвердит человек" in NICHES["services"]["fields"]["order_rules"]
    assert "ИИ-помощник" in page


def test_prices_on_the_page_follow_the_tariffs(monkeypatch):
    monkeypatch.setenv("PRICE_TIER_PRO", "35")
    assert "35 $" in gp.render_guide("coffee")


def test_index_sitemap_and_robots():
    index = gp.render_index()
    assert all(f'/guides/{s}"' in index for s in gp.GUIDES)
    xml = gp.sitemap("https://infragram.example")
    assert len(re.findall("<loc>", xml)) == len(gp.GUIDES) + 2
    robots = gp.robots("https://infragram.example")
    assert "Sitemap: https://infragram.example/sitemap.xml" in robots and "Disallow: /api/" in robots
