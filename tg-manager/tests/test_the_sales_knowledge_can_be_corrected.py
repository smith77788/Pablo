"""Вопрос, доставку и промокод можно было только удалить и завести заново.

У менеджера продаж правку умел ТОЛЬКО товар. Вопрос базы знаний, способ
доставки и промокод правились лишь через удаление: ошибся в ответе — набирай
вопрос, ответ, ключевые слова и приоритет снова. У промокода это дороже всего:
удаление гасит его СРАЗУ (о чём честно предупреждает экран), то есть «удалить
и завести заново» ради смены процента — это окно, в котором клиент получает
отказ по живому коду.

При этом движок правку умел давно: `update_faq` (ручка была, экран её не
звал), `update_delivery` и `update_promo` (ни ручки, ни единого вызова). Тот
самый класс «механизм исправен и не выполняется ни разу»: функция ждала, пока
её позовут.

Форма правки — ТА ЖЕ, что у добавления (как уже сделано у товара): вторая
форма разошлась бы с первой на первом же новом поле.

Падает без фикса: PATCH-ручек доставки и промокода нет, в строках нет ✏️,
отправка идёт POST'ом и плодит дубли вместо правки.
"""
import pathlib

from tests.miniapp_source import api_routes, py_function

_ROOT = pathlib.Path(__file__).resolve().parent.parent
SCREEN = (_ROOT / "mini_app" / "screens" / "sales_manager.js").read_text(encoding="utf-8")
ENGINE = (_ROOT / "services" / "bot_sales_persona.py").read_text(encoding="utf-8")


def _js(name: str) -> str:
    i = SCREEN.index("function " + name + "(")
    start = SCREEN.index("{", i)
    depth = 0
    for j in range(start, len(SCREEN)):
        if SCREEN[j] == "{":
            depth += 1
        elif SCREEN[j] == "}":
            depth -= 1
            if depth == 0:
                return SCREEN[start:j + 1]
    raise AssertionError("не закрыта функция " + name)


def test_the_routes_exist():
    routes = api_routes()
    for path in ("/api/miniapp/sales/faq/{fid}",
                 "/api/miniapp/sales/delivery/{did}",
                 "/api/miniapp/sales/promo/{prid}"):
        assert path in routes, "нет маршрута правки: " + path


def test_the_update_handlers_go_through_the_engine():
    for name, call in (("sp_delivery_update", "update_delivery("),
                       ("sp_promo_update", "update_promo(")):
        fn = py_function("services/mini_app_sales.py", name)
        assert call in fn, name + " правит мимо движка"
        assert '"Не найдено"' in fn, (
            name + ": чужой или пропавший id обязан быть 404, а не «ок»")


def test_the_owner_is_checked_by_the_query_itself():
    # У правки нет калитки-проверки владельца в обработчике — её держит сам
    # запрос движка (`WHERE id=$N AND owner_id=$M`), и это единственное, что
    # отделяет чужой промокод от своего.
    for fn in ("update_delivery", "update_promo", "update_faq"):
        i = ENGINE.index("async def " + fn + "(")
        body = ENGINE[i:ENGINE.index("async def ", i + 10)]
        assert "AND owner_id=$" in body, fn + ": правка без скоупа владельца"


def test_the_money_fields_are_parsed_before_the_engine():
    fn = py_function("services/mini_app_sales.py", "sp_promo_update")
    assert "to_cents(" in fn, (
        "минимальная сумма приходит с экрана строкой «1200.50» — без разбора "
        "в копейки движок получил бы её как есть")
    fn = py_function("services/mini_app_sales.py", "sp_delivery_update")
    assert "to_cents(" in fn, "цена доставки приходит строкой"


def test_the_rows_offer_editing():
    for call in ("spEditFaq(", "spEditDelivery(", "spEditPromo("):
        assert call in SCREEN, "в строке нет правки: " + call


def test_editing_sends_patch_not_post():
    for fn_name, path in (("spAddFaq", "'/api/miniapp/sales/faq/'"),
                          ("spAddDelivery", "'/api/miniapp/sales/delivery/'"),
                          ("spAddPromo", "'/api/miniapp/sales/promo/'")):
        body = _js(fn_name)
        assert "PATCH" in body, fn_name + " при правке всё ещё добавляет копию"
        assert path in body, fn_name + " шлёт правку не по тому адресу"


def test_the_promo_code_itself_is_not_rewritten():
    """Тело ИМЕННО PATCH-запроса, а не окно в 600 знаков вокруг слова PATCH.

    Окно фиксированной длины с отрицательным утверждением выключается молча:
    сдвинулся код — окно промахнулось — «code: здесь нет» стало правдой, и
    проверка перестала проверять. Это и поймал
    tests/test_no_silently_disabled_guards.py. Границы берём по самому вызову:
    от `'PATCH'` до конца его `JSON.stringify({...})`.
    """
    body = _js("spAddPromo")
    assert "PATCH" in body, "правка промокода больше не шлёт PATCH"
    tail = body[body.index("PATCH"):]
    start = tail.index("JSON.stringify({")
    payload = tail[start + len("JSON.stringify({"):]
    payload = payload[:payload.index("}")]
    assert payload.strip(), "у PATCH-запроса не видно тела — проверять нечего"
    assert "code:" not in payload, (
        "смена кода правкой выглядит как «тот же промокод», которым он уже не "
        f"является: по старому коду клиенты могли получить скидку; тело: {payload}")


def test_deleting_what_is_being_edited_leaves_the_form():
    for fn_name, reset in (("spDelFaq", "_spEditResetFaq()"),
                           ("spDelDelivery", "_spEditResetDelivery()"),
                           ("spDelPromo", "_spEditResetPromo()")):
        body = _js(fn_name)
        assert reset in body, (
            fn_name + ": «Сохранить» ушло бы в несуществующий id")
