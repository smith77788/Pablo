"""Подстрока — не вызов: ручка, чей путь начинает путь соседа, была «достижима».

Сторож достижимости (`tests/test_every_route_has_a_door.py`) искал префикс
ручки во фронте обычным `in`. Но путь одной ручки бывает НАЧАЛОМ пути другой:

  * `/api/miniapp/sales/order` — начало живого `/api/miniapp/sales/orders`;
  * `/api/miniapp/accounts/export` — начало живого `.../accounts/export_json`.

Обе прятались за соседом всю свою жизнь. Цена конкретная: правку заказа не звал
ни один экран (бот принимал заказы, владелец мог только смотреть), а таблица
флота с доверием, кулдауном и последним использованием не скачивалась ниоткуда.
Мерка теперь требует, чтобы сразу за префиксом шёл разделитель, а не
продолжение слова.
"""
import pathlib

# Экраны вынесены в screens/*.js: читать один монолит значит ослепнуть
# после очередного выноса (tests/test_tests_do_not_pin_the_monolith.py).
from tests.miniapp_source import miniapp_everything  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _door_test():
    import importlib
    import sys
    sys.path.insert(0, str(ROOT / "tests"))
    return importlib.import_module("test_every_route_has_a_door")


def test_a_longer_neighbour_is_not_a_door():
    mod = _door_test()
    front = "api('/api/miniapp/accounts/export_json', {method:'GET'})"
    assert not mod._prefix_called("/api/miniapp/accounts/export", front), (
        "сосед с более длинным именем снова считается дверью"
    )
    # А настоящий вызов по-прежнему дверь — в обеих формах, кавычкой и слэшем.
    assert mod._prefix_called("/api/miniapp/accounts/export",
                              "openTicketLink('/api/miniapp/accounts/export')")
    assert mod._prefix_called("/api/miniapp/sales/order",
                              "api('/api/miniapp/sales/order/' + oid)")


def test_the_fleet_table_has_a_button():
    js = (ROOT / "mini_app" / "screens" / "accounts_list.js").read_text(encoding="utf-8")
    assert "async function exportAccountsCsv" in js
    assert "'/api/miniapp/accounts/export'" in js
    html = miniapp_everything()
    assert "exportAccountsCsv()" in html
    # Это не замена выгрузки списка, а вторая дверь — состав полей разный.
    # 24.12.2026: канон заменил выгрузку JSON на Excel, имя двери изменилось.
    assert "exportAccountsXlsx()" in html


def test_the_csv_export_is_still_scoped_to_the_owner():
    src = (ROOT / "services" / "mini_app_accounts.py").read_text(encoding="utf-8")
    start = src.index("async def accounts_export(")
    body = src[start: src.index("\n    async def ", start + 10)]
    assert "WHERE owner_id=$1" in body
    # Вся платформа — только по явному запросу админа, не по умолчанию.
    # 14.12.2026: дверь переименована канонной веткой
    # (`_wants_platform_scope` -> `_platform_read_requested` плюс отдельный
    # `_platform_read_denial`), поведение то же. Пинить прежнее имя значит
    # краснеть на живом коде — ровно случай «переименовал дверь, поищи её имя
    # в tests/» из CLAUDE.md.
    assert "_platform_read_requested(request)" in body
    assert "_platform_read_denial(uid)" in body, (
        "запрос всей платформы больше не проверяет право на неё")
