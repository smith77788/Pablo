"""Сообщение «нужен другой тариф» всегда даёт куда нажать.

Экран «Что пишут боту» на закрытом тарифе показывал рамку с текстом и НИ
ОДНОЙ кнопки: владелец читал, что раздел откроется после смены тарифа, и
упирался в текст. То же самое — в правилах автоответов. Обход экранов видел
такой экран как «почти мёртвый»: одно действие, кнопка «назад».

Мерка проверяет себя: рамка без кнопки, подложенная к исходнику, обязана
найтись, иначе проверка ничего не проверяет.
"""
import re

from tests.miniapp_source import miniapp_everything

WALL = re.compile(r"UI\.alert\(\{")


def _blocks(src):
    out = []
    for m in WALL.finditer(src):
        j = m.end()
        depth, k = 1, j
        while k < len(src) and depth:
            if src[k] == "{":
                depth += 1
            elif src[k] == "}":
                depth -= 1
            k += 1
        out.append(src[j - 1:k])
    return out


def _walls(src):
    return [b for b in _blocks(src)
            if ("тариф" in b.lower() or "Доступно с" in b) and "buttonHtml" not in b]


def _plain_walls(src):
    """Стена, написанная не рамкой, а голой разметкой: кнопки в ней нет вовсе."""
    out = []
    for m in re.finditer(r"innerHTML\s*=\s*'<div[^']*тариф[^']*'", src):
        out.append(m.group(0))
    return out


def test_the_measure_sees_a_wall_without_a_door():
    planted = "UI.alert({severity:'medium', title:'Доступно с тарифа Pro', detail:'нет'});"
    assert _walls(planted), "мерка не видит рамку без кнопки — проверять ей нечем"


def test_no_tariff_wall_is_left_without_a_button():
    left = _walls(miniapp_everything())
    assert not left, (
        f"рамка про тариф без кнопки: {[b[:80] for b in left]} — "
        "владельцу некуда нажать")


def test_no_tariff_wall_is_written_as_plain_markup():
    """Та же стена, но голой разметкой: кнопке там взяться неоткуда."""
    planted = "box.innerHTML = '<div>Доступно с тарифа Enterprise.</div>'"
    assert _plain_walls(planted), "мерка не видит стену голой разметкой"
    left = _plain_walls(miniapp_everything())
    assert not left, f"стена про тариф без кнопки: {left}"


def test_the_button_leads_to_the_tariffs_screen():
    src = miniapp_everything()
    assert "async function openBilling(" in src, "экрана тарифов нет"
    assert src.count("UI.button('Тарифы и оплата', 'openBilling')") >= 4, (
        "кнопка ведёт не на экран тарифов")
