"""Регрессия: каждый хендлер-функция в mini_app_api.py обязана быть
зарегистрирована как маршрут (app.router.add_*).

Найденный баг (аудит правила №1 CLAUDE.md — «трассировка полной цепочки»):
коммит 3c4c4092 добавил 4 хендлера (uch_bulk_merge/export/importance/rating,
контакт-менеджер) с реальной логикой внутри, но НИ ОДИН из них не был
зарегистрирован через app.router.add_*. Обращение к этим «маршрутам» всегда
давало 404 — обратный класс бага прошлым дохлым кнопкам (там UI звал
несуществующий маршрут; здесь маршрут не существовал вообще, хотя код для
него был написан и мог быть вызван UI в любой момент).

Этот тест ловит ЛЮБОЙ будущий хендлер, оставленный незарегистрированным, не
только эти четыре — статический скан всего файла.
"""
from __future__ import annotations

import re


def _load_source() -> str:
    """Весь API-слой мини-аппа, а не один файл.

    Ручки переезжают из 25-тысячестрочного mini_app_api.py в соседние модули
    services/mini_app_*.py (контакты, прокси, сценарии…). Скан по одному файлу
    после каждого выноса объявлял живые маршруты незарегистрированными.
    """
    from tests.miniapp_source import api_source

    return api_source()


# Ручка бывает смонтирована ЧЕРЕЗ ФАБРИКУ: `make_handlers(pool)` возвращает
# `get, post`, вызывающий раскладывает их по своим именам
# (`crm_alert_get, crm_alert_post = …`) и регистрирует уже ЭТИ имена. Для скана
# по именам функция `post` выглядела мёртвой, хотя маршрут живой — тот самый
# класс «код уехал в одно место, измеритель остался смотреть на прежнюю форму»
# из CLAUDE.md. Фабрику признаём монтированием, когда есть ОБА признака: её
# результат разложен в имена и КАЖДОЕ из них зарегистрировано.
_FACTORY_CALL = re.compile(r"^[ \t]*([\w,][\w, \t]*?)[ \t]*=[ \t]*[\w.]*make_handlers\(", re.M)
_FACTORY_DEF = re.compile(r"^def make_handlers\(.*?(?:^(?=\S)|\Z)", re.M | re.S)
_RETURN_TUPLE = re.compile(r"^\s{4}return ([\w,\s]+)$", re.M)


def _factory_mounted(src: str, registered: set[str]) -> set[str]:
    out: set[str] = set()
    mounted = False
    for m in _FACTORY_CALL.finditer(src):
        names = [n.strip() for n in m.group(1).split(",") if n.strip()]
        if names and all(n in registered for n in names):
            mounted = True
    if not mounted:
        return out
    for block in _FACTORY_DEF.finditer(src):
        for ret in _RETURN_TUPLE.findall(block.group(0)):
            out.update(n.strip() for n in ret.split(",") if n.strip())
    return out


def test_no_orphaned_route_handlers():
    src = _load_source()

    # Хендлер-подобные функции: async def name(request: web.Request) -> web.Response
    handler_defs = re.findall(r"async def (\w+)\(request: web\.Request\)", src)
    assert handler_defs, "не нашли ни одного хендлера — сломан сам скан"

    # Всё, что зарегистрировано через app.router.add_get/post/put/delete(..., name)
    registered = set(re.findall(r"app\.router\.add_\w+\([^)]*?,\s*(\w+)\s*[,)]", src, re.S))
    registered |= _factory_mounted(src, registered)

    # Приватные хелперы (ведущее подчёркивание) — намеренно не маршруты,
    # вызываются напрямую другими хендлерами (напр. _admin_target).
    orphans = [h for h in handler_defs if h not in registered and not h.startswith("_")]

    assert not orphans, (
        "хендлеры определены, но ни разу не зарегистрированы как маршрут "
        f"(мёртвый код, обращение к ним даёт 404): {orphans}"
    )


def test_the_factory_rule_needs_both_halves():
    """Пробник послабки: незарегистрированная фабрика ничего не оправдывает."""
    half = """
def make_handlers(pool):
    async def get(request: web.Request) -> web.Response:
        return None
    return get, post
"""
    assert not _factory_mounted(half, set()), (
        "фабрика без регистрации её результата объявляет живыми любые ручки")
    whole = half + '\n    a, b = mod.make_handlers(pool)\n'
    assert not _factory_mounted(whole, set()), "имена не зарегистрированы"
    assert _factory_mounted(whole, {"a", "b"}) == {"get", "post"}
    # И на живом слое: ровно две ручки CRM-уведомлений, не больше. Имена здесь
    # НЕ «get/post»: фабрика возвращает уже говорящие `crm_alert_get` и
    # `crm_alert_post`, и ровно их регистрирует вызывающий (14.12.2026 —
    # проверка держала прежнюю форму имён и краснела на живом слое).
    src = _load_source()
    reg = set(re.findall(r"app\.router\.add_\w+\([^)]*?,\s*(\w+)\s*[,)]", src, re.S))
    assert _factory_mounted(src, reg) == {"crm_alert_get", "crm_alert_post"}


def test_uch_bulk_handlers_specifically_registered():
    # Явная регрессия на конкретно найденный баг — если кто-то случайно уберёт
    # регистрацию обратно, тест упадёт даже если общий скан выше сломается.
    src = _load_source()
    for path, handler in (
        ("/api/miniapp/uch/bulk/merge", "uch_bulk_merge"),
        # /uch/bulk/export удалён: выгрузка отмеченных идёт тем же
        # GET /uch/export/{fmt}?ids=…, что и весь хаб и текущий срез.
        ("/api/miniapp/uch/bulk/importance", "uch_bulk_importance"),
        ("/api/miniapp/uch/bulk/rating", "uch_bulk_rating"),
    ):
        assert f'app.router.add_post("{path}", {handler})' in src, (
            f"маршрут {path} -> {handler} не зарегистрирован"
        )
