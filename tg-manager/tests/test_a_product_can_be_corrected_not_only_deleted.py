"""Товар менеджера продаж можно исправить, и у него есть артикул с описанием.

ДВЕ НАХОДКИ.

1. Правка жила ТОЛЬКО на сервере: ручка PATCH `/api/miniapp/sales/product/{prid}`
   и `bot_sales_persona.update_product` были написаны и скоуплены по владельцу, а
   в приложении товар можно было лишь завести и удалить. Опечатка в цене стоила
   артикула, вариантов, описания и остатка — всё заводилось заново.

2. Артикул и описание сервер принимал и хранил всегда, а формы для них не было.
   При этом поле «с этим берут» (`related_skus`) ссылается на АРТИКУЛЫ, завести
   которые было негде, а описание товара — единственное, из чего менеджер-бот
   может рассказать о товаре своими словами.

Проверяем форму, режим правки и выход из него, когда правимый товар удалили.
"""
import re

_JS = "mini_app/screens/sales_manager.js"


def _src():
    return open(_JS, encoding="utf-8").read()


def _fn(name):
    src = _src()
    i = src.index(f"function {name}(")
    j = src.index("\n}", i)
    return src[i:j]


def test_the_form_has_a_sku_and_a_description():
    src = _src()
    assert "id=\"np_sku\"" in src
    assert "id=\"np_desc\"" in src
    fn = _fn("spAddProduct")
    assert "np_sku" in fn and "np_desc" in fn
    assert "sku: sku" in fn and "description: desc" in fn


def test_a_product_row_offers_the_edit():
    fn = _fn("_spRenderProducts")
    assert "spEditProduct(" in fn
    # Артикул видно в строке, иначе «с этим берут» не на что сослаться.
    assert "арт." in fn


def test_editing_fills_the_same_form_and_saves_by_patch():
    fn = _fn("spEditProduct")
    for field in ("np_name", "np_price", "np_sku", "np_desc", "np_variants",
                  "np_stock", "np_related", "np_min_qty", "np_unit"):
        assert field in fn, field
    save = _fn("spAddProduct")
    assert "_SP_EDIT_PRID !== null" in save
    assert "method: 'PATCH'" in save
    assert "'/api/miniapp/sales/product/' + _SP_EDIT_PRID" in save


def test_an_empty_stock_can_be_restored_while_editing():
    # Пустой остаток значит «неограниченно»; при правке это состояние обязано
    # возвращаться, иначе число ставится навсегда.
    fn = _fn("spAddProduct")
    assert "stockRaw !== '' || _SP_EDIT_PRID !== null" in fn


def test_deleting_the_product_being_edited_leaves_the_edit_mode():
    fn = _fn("spDelProduct")
    assert "_spEditReset()" in fn


def test_the_screen_speaks_russian():
    for name in ("spEditProduct", "spAddProduct"):
        assert re.search(r"[А-Яа-я]", _fn(name)), name


def test_the_route_it_calls_really_exists():
    src = open("services/mini_app_sales.py", encoding="utf-8").read()
    assert ('add_patch("/api/miniapp/sales/product/{prid}", sp_product_update)') in src
    # Пробник: ручка заведения, которой экран пользовался и раньше.
    assert ('add_post("/api/miniapp/sales/persona/{pid}/product", sp_product_add)') in src
