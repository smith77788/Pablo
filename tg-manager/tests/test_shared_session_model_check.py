"""Второе подключение к сессии не открывается ни при каком порядке событий.

Перебор порядков событий (tests/session_model.py) гоняет НАСТОЯЩИЙ код общего
подключения, мьютекса сессии и проверки аккаунта по всем последовательностям
событий до заданной длины: операции подключаются, работают, отпускают,
переподключаются и отменяются, проверка аккаунта приходит в любой момент,
сеть рвётся, запрос зависает, подключение «стареет», время идёт. После
каждого шага проверяется главное правило — не больше одного открытого сокета
на сессию; в конце каждого пути — что ничего не повисло и не утекло.

На коде до правки перебор нашёл четыре пути, все через одну дыру мьютекса:
Telethon снимает `is_connected()` в НАЧАЛЕ отключения, а сокет закрывает
позже, и мьютекс отдавал сессию, пока сокет ещё открыт; плюс запоздалое
освобождение снимало чужую «слепую» запись. Эти пути закреплены ниже как
регрессии.
"""
from __future__ import annotations

import pytest

from services import account_manager as am
from tests import session_model as m


def _assert_clean(rep: m.Report) -> None:
    assert rep.counterexample is None, m.format_report(rep)


# ── полный перебор ───────────────────────────────────────────────────────────

def test_two_operations_and_both_checks_never_open_a_second_connection():
    rep = m.explore(m.Config(ops=2, checks=("ro", "rw")), max_depth=7)
    _assert_clean(rep)
    assert rep.states > 3000, "перебор обязан реально пройти тысячи состояний"


def test_three_operations_and_a_check_never_open_a_second_connection():
    rep = m.explore(m.Config(ops=3, checks=("ro",)), max_depth=6)
    _assert_clean(rep)


# ── перебор не беззубый ─────────────────────────────────────────────────────

def test_checker_catches_a_mutex_that_lets_everyone_in(monkeypatch):
    monkeypatch.setattr(am, "_try_acquire_session", lambda key, health_hold=None: True)
    rep = m.explore(m.Config(ops=2, checks=("ro",)), max_depth=6, liveness=False)
    assert rep.counterexample is not None
    assert any("второе подключение" in v for v in rep.violations)
    assert len(rep.counterexample) <= 4, m.format_report(rep)


# ── пути, которые перебор нашёл на коде до правки ───────────────────────────

FOUND_BEFORE_FIX = {
    # Общее подключение закрывается после простоя; проверка аккаунта приходит,
    # пока сокет ещё открыт, а запись мьютекса старше пяти минут.
    "idle_close_then_check": (
        m.Config(ops=2, checks=("ro",)),
        ("start O0", "O0:connect c2 -> ok #0", "age", "O0:cmd -> release #0",
         "tick", "start H-ro")),
    # Запрос через общее подключение завис; его закрывают мимо обёртки
    # disconnect, и следующая операция подключается поверх закрывающегося.
    "stalled_then_next_operation": (
        m.Config(ops=2, checks=("ro",)),
        ("start O0", "O0:connect c2 -> ok #0", "start H-ro", "tick", "age",
         "start O1")),
    # Сеть оборвала общее подключение; проверка подобрала сессию, а запоздалое
    # освобождение старого подключения сняло её запись — операция открыла
    # третье поверх второго.
    "late_release_drops_checks_record": (
        m.Config(ops=2, checks=("rw",)),
        ("start O0", "O0:connect c2 -> ok #0", "drop c2", "age", "start H-rw",
         "start O1")),
    # Проверка аккаунта с изменениями закрывает своё подключение, а операция
    # в это время получает сессию.
    "check_closing_then_operation": (
        m.Config(ops=2, checks=("rw",)),
        ("start H-rw", "H-rw:connect c1 -> ok #0", "H-rw:req c1 -> ok #0", "age",
         "start O0")),
}


@pytest.mark.parametrize("name", sorted(FOUND_BEFORE_FIX))
def test_path_found_before_the_fix_is_safe_now(name):
    cfg, path = FOUND_BEFORE_FIX[name]
    out = m.run(cfg, path)
    assert out.violations == [], (name, out.violations)
    assert out.leftovers == [], (name, out.leftovers)
    # И с этой точки — все продолжения ещё на три шага.
    seen = 0
    for ch in out.choices:
        nxt = m.run(cfg, path + (ch,))
        assert nxt.violations == [] and nxt.leftovers == [], (name, ch, nxt.violations, nxt.leftovers)
        seen += 1
    assert seen > 0


def test_holder_stays_on_shared_connection_while_it_reconnects():
    """Держатель не уходит в «отдельный» клиент, пока общее переподключается.

    До правки обращение к держателю в эту минуту строило отдельный клиент на
    ту же сессию, а доля держателя в общем подключении не отдавалась до
    сборки мусора: подключение и мьютекс висели."""
    cfg = m.Config(ops=2, checks=("ro",))
    path = ("start O0", "O0:connect c2 -> ok #0", "drop c2", "start O1",
            "O0:cmd -> use #0", "O0:cmd -> reconnect #1")
    out = m.run(cfg, path)
    assert out.violations == [] and out.leftovers == [], (out.violations, out.leftovers)


# ── правила мьютекса напрямую ───────────────────────────────────────────────

class _Client:
    def __init__(self, connected=True):
        self.connected = connected

    def is_connected(self):
        return self.connected


def test_closing_client_still_holds_an_old_record():
    key = "s:model-closing"
    c = _Client()
    assert am._try_acquire_session(key)
    am._note_session_holder(key, c)
    with am._session_inuse_lock:
        ts, ref = am._session_inuse[key]
        am._session_inuse[key] = (ts - 10_000, ref)
    c.connected = False            # Telethon снял флаг в начале disconnect
    am._mark_closing(c, True)
    assert not am._try_acquire_session(key), "сокет ещё закрывается — сессия занята"
    am._mark_closing(c, False)
    am._release_session(key, c)
    assert am._try_acquire_session(key)
    am._release_session(key)


def test_release_naming_a_client_does_not_drop_a_blind_record():
    key = "s:model-blind"
    old = _Client(connected=False)
    assert am._try_acquire_session(key)      # кто-то другой подключается
    am._release_session(key, old)            # запоздалое освобождение прежнего
    assert not am._try_acquire_session(key), "чужая слепая запись обязана остаться"
    am._release_session(key)                 # своя — снимается без клиента
    assert am._try_acquire_session(key)
    am._release_session(key)
