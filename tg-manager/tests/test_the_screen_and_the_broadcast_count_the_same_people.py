"""Список звал человека «Активен», а рассылка его не брала.

Достижимость подписчика у рассылки считается по ТРЁМ колонкам: `is_active`,
`is_blocked`, `suspect` — так её считают `broadcaster`, авто-воронка,
кампания согласий и движок ЛС. Экран подписчиков знал только первую. Поэтому
человек, заблокировавший бота, стоял в списке «🟢 Активен», а в число
получателей не попадал: два честных числа продукта расходились без
объяснения, и владелец читал это как поломку счётчика.

Теперь срез и подпись строки значат ровно то же, что аудитория рассылки, и
строка называет ПРИЧИНУ («Заблокировал бота», «Помечен подозрительным»), а не
общее «Неактивен».

Проверено на живой базе 13.12.2026 (четверо: активный, неактивный,
заблокировавший, подозрительный): срез «получат» → [1], «не получат» →
[2,3,4], аудитория рассылки → [1] — то же самое.

Падает без фикса: срез считает одну колонку, строка не знает причины,
выгрузка называет колонку «активен».
"""
import pathlib

from tests.miniapp_source import py_function

_ROOT = pathlib.Path(__file__).resolve().parent.parent
BOTS = (_ROOT / "services" / "mini_app_bots.py").read_text(encoding="utf-8")
BC = (_ROOT / "services" / "broadcaster.py").read_text(encoding="utf-8")
SCREEN = (_ROOT / "mini_app" / "screens" / "bot_detail.js").read_text(encoding="utf-8")


def test_the_slice_counts_all_three_columns():
    door = BOTS[BOTS.index("_SUBS_SLICE = ("):BOTS.index("def _subs_slice(")]
    for col in ("is_active", "is_blocked", "suspect"):
        assert col in door, (
            "срез «получат рассылку» обязан считать ту же достижимость, что "
            "рассылка: не хватает " + col)


def test_the_broadcast_still_counts_those_columns():
    # Пробник на заведомо живом примере: если рассылка перестанет смотреть эти
    # колонки, сверять экран будет не с чем — и чинить надо будет здесь.
    assert "is_blocked=FALSE AND suspect=FALSE" in BC, (
        "аудитория рассылки больше не считается по этим колонкам — проверку "
        "выше надо пересмотреть вместе с ней")


def test_the_row_knows_why_it_will_not_be_reached():
    fn = py_function("services/mini_app_bots.py", "bot_subscribers")
    assert "bu.is_blocked" in fn and "bu.suspect" in fn, (
        "строка не знает причины: экрану остаётся общее «Неактивен»")
    assert "function bsReach(" in SCREEN, "причина не названа на экране"
    for word in ("Заблокировал бота", "Помечен подозрительным", "Получит рассылку"):
        assert word in SCREEN, "нет подписи: " + word


def test_the_badge_follows_the_same_rule():
    assert "bsWillGet(u)" in SCREEN, (
        "значок строки красился по is_active — то есть зелёным у того, кто "
        "рассылку не получит")


def test_the_export_column_answers_the_real_question():
    fn = py_function("services/mini_app_bots.py", "bot_subscribers_export")
    assert '"will_receive"' in fn, (
        "колонка «активен» отвечала на другой вопрос, чем тот, ради которого "
        "выгрузку несут наружу")
    assert "заблокировал бота" in fn, "в выгрузке нет причины"
