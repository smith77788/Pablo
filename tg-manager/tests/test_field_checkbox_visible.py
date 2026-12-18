"""Чекбоксы внутри `.field` были невидимы — выбрать аккаунты для инвайта нельзя.

ЖАЛОБА ПОЛЬЗОВАТЕЛЯ: «не выбираются аккаунты для инвайтинга», «кривые окна в
разделах».

ЧТО БЫЛО СЛОМАНО. Правило `.field textarea,.field input,.field select` писалось
под ввод ТЕКСТА: `width:100%`, `padding:10px 12px`, `appearance:none`. Селектор
`input` без уточнения типа накрывал и чекбоксы: `appearance:none` отключает
нативную отрисовку (галочки нет, своей замены не написано), а `width:100%`
растягивает контрол на всю строку. Замер в браузере: 7 контролов рендерились
**0×0 пикселей** — их нельзя было ни увидеть, ни нажать.

Задеты: список аккаунтов-инвайтеров (`#massInviteAccsWrap`) и «Что копировать» в
клон-адаптации (`clFname`…`clFcmds`). Пользователь тыкал в аккаунты, ничего не
происходило, и инвайт уходил «на все активные» — то есть выбор не работал молча.

Почему это дожило до жалобы: часть чекбоксов по приложению несёт инлайновый
`width:18px;height:18px` — симптом лечили поштучно там, где замечали, не находя
общей причины. Ниже причина снята один раз и закреплена гейтом.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")


def _css() -> str:
    return "\n".join(m.group(1) for m in re.finditer(r"<style>(.*?)</style>", HTML, re.DOTALL))


def test_checkbox_override_exists():
    css = _css()
    m = re.search(r"\.field input\[type=checkbox\][^{]*\{([^}]*)\}", css)
    assert m, (
        "нет правила, возвращающего чекбоксам нативный вид: правило для текстовых "
        "полей делает их невидимыми"
    )
    declarations = dict(part.split(":", 1) for part in m.group(1).split(";") if ":" in part)
    assert declarations.get("appearance") == "auto", (
        "appearance:none оставляет пустой прямоугольник — галочки не будет никогда"
    )
    width = declarations.get("width", "")
    # Явные 24px увеличивают цель под палец и не растягивают её на всю строку.
    # auto остаётся допустимым нативным размером; 100% и нулевая ширина — нет.
    fixed = re.fullmatch(r"([1-9]\d*)px", width)
    assert width == "auto" or (fixed and int(fixed.group(1)) >= 24), (
        "чекбокс должен иметь нативную или фиксированную ненулевую ширину")


@pytest.mark.parametrize("width", ["auto", "24px", "32px"])
def test_checkbox_guard_accepts_native_or_touch_size(monkeypatch, width):
    monkeypatch.setitem(globals(), "_css", lambda: (
        ".field input[type=checkbox],.field input[type=radio]{"
        f"width:{width};appearance:auto}}"))
    test_checkbox_override_exists()


@pytest.mark.parametrize("declarations", [
    "width:100%;appearance:auto", "width:0;appearance:auto",
    "width:0px;appearance:auto", "width:1px;appearance:auto",
    "width:24px;-webkit-appearance:auto;appearance:none",
])
def test_checkbox_guard_rejects_invisible_or_stretched_controls(monkeypatch, declarations):
    monkeypatch.setitem(globals(), "_css", lambda: (
        f".field input[type=checkbox],.field input[type=radio]{{{declarations}}}"))
    with pytest.raises(AssertionError):
        test_checkbox_override_exists()


def test_override_covers_radio_too():
    css = _css()
    m = re.search(r"\.field input\[type=checkbox\][^{]*\{", css)
    assert m and "radio" in css[m.start():m.start() + 120], (
        "радио-кнопки ломаются тем же правилом — исключать надо оба типа"
    )


def test_override_comes_after_the_text_rule():
    """Каскад: правило-исключение обязано идти ПОСЛЕ общего, иначе не победит."""
    css = _css()
    general = css.find(".field textarea,.field input,.field select{")
    override = css.find(".field input[type=checkbox]")
    assert general != -1 and override != -1
    assert override > general, "исключение выше общего правила не сработает"


def test_invite_account_checkboxes_are_in_a_field():
    """Проверка предпосылки: если разметку переделают и чекбоксы уедут из `.field`,
    правило-исключение станет неактуальным — тест должен это заметить."""
    m = re.search(r'<div id="massInviteAccsWrap"', HTML)
    assert m, "список аккаунтов-инвайтеров не найден"
    head = HTML[max(0, m.start() - 400):m.start()]
    assert 'class="field"' in head, (
        "список выехал из .field — перепроверить, каким правилом теперь стилизуются "
        "чекбоксы"
    )


def test_no_bare_appearance_none_on_checkboxes_anywhere():
    """Тот же дефект не должен приезжать через инлайновые стили."""
    bad = re.findall(r'<input[^>]*type=["\']?checkbox[^>]*appearance:\s*none', HTML)
    assert not bad, f"чекбокс с appearance:none — снова невидим: {bad[:3]}"
