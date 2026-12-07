"""Старт не молчит: bootstrap-сервер отдаёт фазу инициализации.

«starting» без деталей прятал, ГДЕ виснет холодный старт (пул/миграции/бот/веб).
Теперь фаза видна в теле health-ответа — при зависшем деплое сразу понятно, на
чём застряли, а не «приложение не грузится».
"""
from __future__ import annotations


def test_set_boot_phase_updates_global():
    import main
    main._set_boot_phase("db-pool+migrations")
    assert main._boot_phase == "db-pool+migrations"
    main._set_boot_phase("web-start")
    assert main._boot_phase == "web-start"


def _main_src() -> str:
    import os
    return open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             "main.py"), encoding="utf-8").read()


def test_phases_are_wired_in_startup():
    """Фазы расставлены вокруг медленных шагов старта.

    Раньше тест требовал ровно три имени, и одно из них — «bot-commands» —
    из кода ушло: регистрация меню команд СНЯТА с пути готовности (она идёт
    в фоне с таймаутом, чтобы медленный ответ Telegram не держал Mini App и
    не жёг бюджет health-check). То есть старт на ней больше не висит, и
    фаза с таким именем врала бы о месте зависания. Тест об этом не узнал, а
    CI в те дни не прогонял тестов вовсе — красное никто не увидел.

    Поэтому здесь проверяется не список имён, а свойство: фаза окружает
    каждый шаг, на котором старт может висеть ДОЛГО (пул с миграциями и
    запуск веб-сервера), между ними стоит ещё хотя бы одна, и health-ответ
    несёт её значение, а не голое «starting».
    """
    import re

    src = _main_src()
    assert 'text=f"starting: {_boot_phase}"' in src, (
        "health-ответ снова отдаёт голое «starting» — где висит старт, не видно")
    phases = re.findall(r'_set_boot_phase\("([^"]+)"\)', src)
    for phase in ("db-pool+migrations", "web-start"):
        assert phase in phases, (
            f"фаза {phase} снята: это медленный шаг старта, и без неё "
            f"зависание на нём неотличимо от зависания на любом другом")
    assert len(phases) >= 3, (
        f"фаз всего {len(phases)}: между пулом и веб-сервером идёт долгая "
        "инициализация, и она обязана называться")
    assert phases.index("db-pool+migrations") < phases.index("web-start"), (
        "порядок фаз в коде не соответствует порядку шагов старта")
    assert all(p.strip() for p in phases), "пустое имя фазы ничего не говорит"
