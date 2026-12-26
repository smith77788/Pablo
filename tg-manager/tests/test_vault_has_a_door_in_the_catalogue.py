"""Хранилище диалогов открывается из «Разделов», а не только с главной.

РЕГРЕССИЯ (найдена 25.12.2026 по жалобе владельца «хранилище исчезло»).
Хранилище никогда не было плиткой каталога: единственный вход в мини-аппе —
плитка в «Быстрых действиях» на главной. Правка «компактная главная»
(06.12.2026) убрала эту сетку в свёрнутый по умолчанию блок «Проекты и другие
разделы». Рассылки и Контакты остались доступны из «Разделов», а Хранилище
пропало из вида целиком: каталог «Разделы», поиск по функциям и боковое меню
строятся из плиток экрана s-more, и его там не было.

test_every_screen_has_a_way_in этого не видел: ссылка на openVault() из
свёрнутого блока для него — тоже вход. Поэтому здесь требуется именно плитка
каталога, которую находит поиск.
"""
from __future__ import annotations

import re

from services.task_sections import section_of_tile
from tests.miniapp_source import miniapp_html

HTML = miniapp_html()


def _catalogue() -> str:
    s = HTML.index('<div class="screen" id="s-more"')
    e = HTML.index("<!-- Админ-панель (только для админов) -->", s)
    return HTML[s:e]


def test_the_catalogue_has_a_vault_tile_that_opens_it():
    tile = re.search(
        r'<div class="mgmt-tile" onclick="openVault\(\)"[^>]*>\s*'
        r'<div class="mgmt-tile-ico">[^<]*</div>\s*'
        r'<div class="mgmt-tile-lbl">Хранилище</div>',
        _catalogue())
    assert len(re.findall(r'class="mgmt-tile" onclick="openVault\(\)"', _catalogue())) == 1
    assert tile, (
        "в «Разделах» нет плитки Хранилища: без неё его нет ни в каталоге, ни "
        "в поиске, ни в боковом меню, а главная держит его в свёрнутом блоке")


def test_the_vault_tile_is_in_a_core_section_not_the_lab():
    sec = section_of_tile("Хранилище")
    assert sec is not None, "Хранилища нет в карте services/task_sections.py"
    assert sec.core and not sec.hidden_by_default, (
        f"Хранилище в разделе «{sec.title}», который скрыт по умолчанию")


def test_search_finds_the_vault_by_the_words_people_use():
    m = re.search(r"'Хранилище':'([^']*)'", HTML[HTML.index("const MODULE_KEYWORDS"):].split("\n};", 1)[0])
    assert m, "у Хранилища нет синонимов для поиска по функциям"
    for word in ("архив", "переписка", "удалённые"):
        assert word in m.group(1), f"поиск «{word}» не найдёт Хранилище"
