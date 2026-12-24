"""Авто-ведение экосистемы включается из приложения, а не только из бота.

РАЗРЫВ. Фоновый цикл `ecosystem_brain.run_auto_management` (запускается из
`main.py`) раз в шесть часов добавляет в экосистему недавно заведённые каналы
владельца и убирает те, что перестали публиковать. Включается он флагом
`meta.auto_manage`, и ЕДИНСТВЕННЫМ переключателем была кнопка в боте
(`bot/handlers/ecosystems.py`). Владелец, который ведёт экосистемы из
мини-аппа, не мог ни включить это, ни даже узнать, включено ли оно: карточка
отдаёт `meta` как jsonb, то есть СТРОКОЙ, и прочитать флаг экран не мог.

Что проверяем: карточка отдаёт флаг отдельным булевым полем; ручка есть,
скоупится и возвращает 404 на чужую экосистему; экран показывает флажок,
честно объясняет, что делает цикл, и возвращает флажок на место при отказе.
"""
import re

from tests.miniapp_source import api_routes, js_function, miniapp_html, miniapp_everything

_NET = "services/mini_app_networks.py"


def _src():
    return open(_NET, encoding="utf-8").read()


def _handler(name, nxt):
    src = _src()
    return src[src.index(f"async def {name}"):src.index(nxt)]


def test_the_card_gives_the_flag_as_a_boolean():
    fn = _handler("ecosystem_detail", "    # Подписи видов дрейфа")
    assert "is_auto_manage_enabled(" in fn
    assert '"auto_manage": bool(auto_manage),' in fn


def test_the_route_exists():
    assert "/api/miniapp/ecosystem/{eco_id}/auto_manage" in api_routes()
    assert ('add_post("/api/miniapp/ecosystem/{eco_id}/auto_manage", '
            "ecosystem_auto_manage)") in _src()


def test_the_handler_is_scoped_and_answers_404_for_a_stranger():
    fn = _handler("ecosystem_auto_manage", "    # Подписи видов дрейфа")
    assert "_get_uid(request)" in fn
    assert 'return _err("Unauthorized", 401)' in fn
    assert "validate_integer(" in fn
    # Скоуп держит сам UPDATE движка, а «не нашлось» — это 404, не 500.
    assert "set_auto_manage(pool, eco_id, uid, enabled)" in fn
    assert '404' in fn


def test_the_screen_shows_the_switch_and_says_what_it_does():
    html = miniapp_everything()
    assert 'id="ecoAutoManage"' in html
    assert "ecoSetAutoManage(this)" in html
    assert "d.auto_manage ? 'checked' : ''" in html
    # Подпись называет ровно то, что делает цикл: добавляет и убирает каналы,
    # ничего не публикует.
    assert "Раз в шесть часов" in html
    assert "операций не создаёт" in html


def test_a_refusal_puts_the_switch_back():
    fn = js_function("ecoSetAutoManage")
    assert "box.checked = !want;" in fn
    assert "'/api/miniapp/ecosystem/" in fn or "/auto_manage`" in fn
    assert "method:'POST'" in fn
    assert re.search(r"[А-Яа-я]", fn)


def test_the_measurer_sees_a_known_healthy_route():
    assert "/api/miniapp/ecosystem/{eco_id}/resync" in api_routes()
