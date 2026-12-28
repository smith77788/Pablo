"""Экран не падает целиком из-за одного отсутствующего блока ответа.

Обход экранов (14.12.2026) поймал `gpEditGoal` на
`THREW: Cannot read properties of undefined (reading 'current')`: форма правки
цели читала `g.progress.current`, `g.progress.target` и `g.progress.days_left`
без единой проверки. Ответ без блока прогресса (старый кэш, частичный ответ,
ответ версии без этого блока) ронял не поле, а ВСЮ форму: экран открывался и
оставался без значений, без кнопки и без объяснения.

Тот же класс, что падение вкладки «Аккаунты» на `last.query`: обращение к
полю через точку — это утверждение, что объект есть, и на границе с ответом
сервера такое утверждение проверяется, а не предполагается.

И заодно — подтверждение массового выключения призрака: число стоит на
кнопке, а текст говорил «на всех аккаунтах».
"""
import re
from pathlib import Path

# Экраны вынесены в screens/*.js: читать один монолит значит ослепнуть
# после очередного выноса (tests/test_tests_do_not_pin_the_monolith.py).
from tests.miniapp_source import miniapp_everything  # noqa: E402

_ROOT = Path(__file__).resolve().parents[1]
_GP = (_ROOT / "mini_app" / "screens" / "growth_plan.js").read_text(encoding="utf-8")
_HTML = miniapp_everything()


def _fn(src: str, name: str) -> str:
    start = src.index("function " + name + "(")
    depth, i, started = 0, start, False
    while i < len(src):
        if src[i] == "{":
            depth += 1
            started = True
        elif src[i] == "}":
            depth -= 1
            if started and depth == 0:
                return src[start:i + 1]
        i += 1
    raise AssertionError(name + ": не нашёл тело")


def _nocomments(src: str) -> str:
    """Без комментариев: разбор находки в них НАЗЫВАЕТ прежний код."""
    return re.sub(r"//[^\n]*", "", src)


def test_the_goal_form_does_not_trust_the_progress_block():
    body = _nocomments(_fn(_GP, "gpEditGoal"))
    assert "g.progress.current" not in body, "форма снова читает поле у блока, которого может не быть"
    assert "g.progress.target" not in body
    assert "g.progress.days_left" not in body
    assert "g.progress || {}" in body, "нет запасного пустого блока"
    assert "pr.current != null" in body, (
        "отсутствие текущего значения снова выглядит как ноль, а не как «не пришло»")


def test_the_goal_form_still_fills_what_it_can():
    body = _fn(_GP, "gpEditGoal")
    assert "gpTarget" in body and "gpDays" in body, "форма перестала заполнять поля"
    assert "gpNewWrap" in body, "форма перестала показываться"


def test_the_ghost_switch_off_names_how_many_it_switches():
    body = _fn(_HTML, "ghostBulkToggle")
    assert "GHOST_BULK_ON" in body, "подтверждение снова обещает «всех»"
    assert "let GHOST_BULK_ON = 0;" in _HTML
    assert "GHOST_BULK_ON = on;" in _HTML, "число берётся не с того же экрана, что кнопка"


# Законные формы защиты: запасной пустой блок (`g.progress || {}`) и РАННИЙ
# ВОЗВРАТ, когда блока нет вовсе (`if (!g || !g.progress) { … return; }`).
# Вторая форма приехала канонной веткой 14.12.2026 — она честнее первой, потому
# что говорит владельцу, почему пусто, — и измеритель объявил её нарушением.
# Форма добавлена И в мерку, И в пробник ниже: иначе следующий, кто её напишет,
# снова упрётся в красное на правильном коде.
_GUARD_FORMS = ("g.progress ||", "(g.progress || {})")


def _unguarded_progress_lines(src: str) -> list[str]:
    out = []
    for ln in _nocomments(src).splitlines():
        if "g.progress" not in ln:
            continue
        if any(f in ln for f in _GUARD_FORMS):
            continue
        # Ранний возврат: строка сама проверяет отсутствие блока и выходит.
        if "!g.progress" in ln and "return" in ln:
            continue
        out.append(ln)
    return out


def test_no_screen_of_the_plan_reads_progress_unguarded():
    """Та же форма обращения живёт ещё в трёх местах экрана цели."""
    bad = _unguarded_progress_lines(_GP)
    assert not bad, "непроверенное чтение блока прогресса: " + "; ".join(bad)


def test_the_probe_still_bites_a_bare_read():
    """Мерка, которая ничего не находит, зелёная всегда.

    Проверяем обе стороны: голое чтение она ловит, а обе законные формы —
    запасной блок и ранний возврат — пропускает.
    """
    assert _unguarded_progress_lines("  const c = g.progress.current;") == [
        "  const c = g.progress.current;"]
    assert _unguarded_progress_lines("  const pr = g.progress || {};") == []
    assert _unguarded_progress_lines(
        "  if (!g || !g.progress) { toast('нет'); return; }") == []
