"""Массовые действия пула прокси обязаны называть СВОЙ масштаб, а не соседний.

Найдено 13.12.2026 на живой базе (owner 990800: четыре прокси, два из них
подтверждённо мёртвые и ОБА назначены аккаунтам):

  dead_all = 2, dead_free = 0, dead_assigned = 2, evacuable = 2 аккаунта.

До правки экран «Пул прокси» показывал:
  • кнопку «🚚 Переселить с мёртвых (2)» — число МЁРТВЫХ ПРОКСИ, тогда как
    переселяет она АККАУНТЫ и только те, чей прокси сторож подтвердил мёртвым
    стриком отказов (`consecutive_failures >= PROXY_DEAD_STREAK`). При одном
    мёртвом прокси с десятью аккаунтами кнопка обещала «1», при десяти мёртвых
    запасных без единого аккаунта — «10» и не делала ничего;
  • подтверждение «Удалить подтверждённо мёртвые прокси?» — при dead_free = 0
    операция не удаляла НИЧЕГО и объясняла это уже постфактум тостом
    «Удалено: 0»;
  • подтверждение ротации без единого числа — на одном живом прокси она
    честно отвечает «Ротировано: 0», и понять почему по экрану нельзя;
  • failover без резервных прокси проверял весь парк и не переводил никого.

Теперь масштаб каждой операции считает сервер (`counts` ручки `/proxies`) ТЕМ
ЖЕ условием, которым работает сама операция, а экран называет его до тапа и
отказывается запускать заведомо пустую операцию.
"""
import re

from tests.miniapp_source import js_function, py_function

_SRC = py_function("services/mini_app_proxies.py", "proxies")


def test_the_server_counts_the_scale_of_every_mass_action():
    for key in ("dead_free", "dead_assigned", "evacuable", "rotatable", "pool_live"):
        assert key in _SRC, f"ручка /proxies не считает масштаб «{key}»"


def test_the_evacuation_scale_is_counted_the_way_the_evacuation_works():
    """Переселение берёт АККАУНТЫ со стриком отказов — счётчик обязан совпадать."""
    scale = _SRC[_SRC.index("AS evacuable") - 600:_SRC.index("AS evacuable")]
    assert "FROM tg_accounts" in scale, "масштаб переселения считается не в аккаунтах"
    assert "PROXY_DEAD_STREAK" in _SRC, "масштаб переселения не знает про стрик отказов"
    assert "consecutive_failures" in scale, (
        "масштаб переселения не сверяется со стриком отказов, а операция сверяется")
    # Та же пара условий стоит в самом переселении.
    evac = py_function("services/mini_app_proxies.py", "proxy_evacuate")
    assert "PROXY_DEAD_STREAK" in evac and "p.is_alive IS FALSE" in evac


def test_the_cleanup_names_only_what_it_will_really_delete():
    fn = js_function("cleanupDeadProxies")
    assert "dead_free" in fn, "чистка мёртвых называет всех мёртвых, а удаляет неназначенные"
    assert "dead_assigned" in fn, "про пропущенные назначенные мёртвые экран молчит до запуска"
    assert re.search(r"_df\s*===\s*0", fn), "заведомо пустая чистка всё ещё запускается"


def test_the_evacuation_button_counts_accounts_not_proxies():
    load = js_function("loadProxies")
    assert "_pc.evacuable" in load, (
        "кнопка переселения снова носит число прокси вместо числа аккаунтов")
    fn = js_function("evacuateDeadProxies")
    assert "PROXY_SCALE.evacuable" in fn or "_ev" in fn
    assert "pool_live" in fn, "экран не говорит, сколько живых прокси примут переезд"


def test_the_rotation_refuses_when_there_is_nothing_to_shuffle():
    fn = js_function("rotateProxies")
    assert "rotatable" in fn and "pool_live" in fn, (
        "подтверждение ротации не называет ни аккаунтов, ни размера пула")
    assert "< 2" in fn, "ротация на одном живом прокси всё ещё запускается"


def test_the_failover_refuses_without_a_single_backup():
    fn = js_function("runProxyFailover")
    assert "PROXY_SCALE.backup" in fn, (
        "failover запускается, не посмотрев, есть ли куда переводить")
    assert "резервн" in fn.lower()
