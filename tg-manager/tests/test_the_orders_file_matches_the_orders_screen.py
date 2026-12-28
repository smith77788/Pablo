"""Выгрузка заказов — это ТОТ ЖЕ срез, что на экране, и она так и подписана.

Выгрузка начинала с отфильтрованной страницы в кэше экрана, а догружала
страницы БЕЗ состояния и поиска. В файле оказывалась смесь отобранного с
неотобранным, с повторами, — и такой файл уносят в бухгалтерию как «заказы по
срезу». Это тот же класс, ради которого параметры списка контактов и их выгрузки
свели в одну функцию.

Теперь запрос выгрузки собирает та же `_spOrdQuery()`, что и список, сбор
начинается с нуля, а подпись под файлом называет срез («срез: ✅ подтверждён,
поиск «ivan»») или честно говорит «весь список».
"""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _js() -> str:
    return (ROOT / "mini_app" / "screens" / "sales_manager.js").read_text(encoding="utf-8")


def _export() -> str:
    js = _js()
    start = js.index("async function spExportOrdersCsv")
    return js[start: js.index("\nfunction ", start + 10)]


def test_the_export_uses_the_same_query_as_the_list():
    js = _js()
    assert "function _spOrdQuery" in js
    fn = _export()
    assert "_spOrdQuery()" in fn
    # Прежняя форма — догрузка без среза — не вернулась.
    assert "'/api/miniapp/sales/orders?limit=500&offset=' + all.length\n        + _spOrdQuery()" in fn


def test_the_export_does_not_start_from_the_filtered_cache():
    fn = _export()
    assert "let all = []" in fn
    assert "_spOrdersCache" not in fn, (
        "сбор снова начинается со страницы экрана — в файл попадёт смесь")


def test_the_file_says_which_slice_it_is():
    fn = _export()
    assert "срез: " in fn and "весь список" in fn
    assert "SP_ORD_STATUSES[SP_ORD_FILTER]" in fn, "срез назван по-русски"


def test_the_file_carries_the_russian_status_and_the_note():
    fn = _export()
    assert "'status_ru'" in fn and "o.status_ru" in fn
    assert "'note'" in fn and "o.note" in fn


def test_the_guard_against_an_endless_loop_is_still_there():
    fn = _export()
    assert "guard++ < 200" in fn
    # И честная подпись, когда файл всё-таки неполный.
    assert "cut" in fn and "не загрузились" in _js()
