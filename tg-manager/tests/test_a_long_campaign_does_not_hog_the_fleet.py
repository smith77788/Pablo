"""Долгая рассылка держала весь флот, и соседняя операция падала «флот занят».

ЧТО БЫЛО. Разовая рассылка ЛС (`_exec_bulk_dm_adhoc`) захватывает флот целиком
— `try_claim_accounts` берёт всё, что дали, — и держит его часами: темп между
сообщениями измеряется десятками секунд на аккаунт. Другая операция того же
владельца, стартовавшая позже, не находит ни одного свободного аккаунта,
крутится в живой очереди и через `_ACCT_WAIT_MAX_MIN` (20 минут) закрывается
словами «все аккаунты 20 мин были заняты другими операциями».

Механизм против этого в продукте уже есть и проверен на живой БД
(`_rebalance_claim` + tests/test_fleet_rebalance_cooperative.py): держатель
пересчитывает свою долю посреди прогона и отдаёт лишнее, учитывая и тех, кто
ЖДЁТ флот. Вызов стоял ровно в одном исполнителе — массовом инвайте.

ЧТО ПРОВЕРЯЕМ. Рассылка тоже делится: вызов встроен в её цикл, троттлится по
времени и стоит ДО выбора аккаунта для получателя (иначе отданный аккаунт ещё
успел бы отправить сообщение). Период дележа — одно число на всех
исполнителей: два независимых разошлись бы молча.
"""
from __future__ import annotations

import ast
import os

import pytest
from tests.worker_source import worker_source


@pytest.fixture(autouse=True)
def _legacy_exclusive_mode():
    """Этот файл проверяет ИСКЛЮЧАЮЩИЙ путь (одна операция и одно подключение
    на аккаунт), который работает при `/fleet_parallel off` и
    FLEET_SHARED_SESSIONS=0. По умолчанию режим совместной работы включён
    (services/shared_sessions), его поведение — в test_shared_fleet_sessions.py."""
    from services import shared_sessions as _ss
    _ss.force(False)
    yield
    _ss.force(None)


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "services", "op_worker.py")


def _executor(name: str) -> ast.AsyncFunctionDef:
    tree = ast.parse(worker_source())  # ядро и драйверы (R7)
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef) and node.name == name:
            return node
    raise AssertionError(f"{name} не найден — ориентир сменился")


@pytest.mark.parametrize("name", ["_exec_bulk_dm_adhoc", "_exec_mass_invite"])
def test_a_long_holder_shares_the_fleet_on_the_fly(name):
    fn = _executor(name)
    src = ast.unparse(fn)
    assert "_rebalance_claim(" in src, (
        f"{name} держит флот до конца прогона: соседняя операция владельца "
        "не получит ни одного аккаунта и закроется «все аккаунты заняты»")
    assert "_REBALANCE_EVERY_S" in src and "time.monotonic()" in src, (
        f"{name} пересчитывает долю без троттлинга — это COUNT(*) по очереди "
        "владельца на каждую цель")


def test_the_share_is_recomputed_before_the_account_is_picked():
    """Иначе отданный аккаунт успеет отправить ещё одно сообщение."""
    fn = _executor("_exec_bulk_dm_adhoc")
    rebalance = [n.lineno for n in ast.walk(fn) if isinstance(n, ast.Call)
                 and ast.unparse(n.func).endswith("_rebalance_claim")]
    picks = [n.lineno for n in ast.walk(fn) if isinstance(n, ast.Call)
             and ast.unparse(n.func).endswith("_pick_acc")]
    assert rebalance and picks, "ориентиры сменились — поправьте проверку"
    assert min(rebalance) < min(picks), (
        "дележ стоит после выбора аккаунта: получатель уйдёт через аккаунт, "
        "который уже отдан другой операции")


def test_the_period_has_one_source_of_truth():
    """Локальная копия периода разошлась бы с остальными молча."""
    tree = ast.parse(worker_source())  # ядро и драйверы (R7)
    at_module = {t.id for node in tree.body if isinstance(node, ast.Assign)
                 for t in node.targets if isinstance(t, ast.Name)}
    assert "_REBALANCE_EVERY_S" in at_module, (
        "период дележа объявлен не на уровне модуля — его не видят соседние "
        "исполнители")
    inside: list[tuple[str, int]] = []
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for node in ast.walk(fn):
            if (isinstance(node, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == "_REBALANCE_EVERY_S"
                            for t in node.targets)):
                inside.append((fn.name, node.lineno))
    assert not inside, f"период переопределён внутри функций: {inside}"


# ── Сам дележ: отдаём долю тому, кто ЖДЁТ флот ───────────────────────────────

class _Pool:
    def __init__(self, waiting: int):
        self.waiting = waiting

    async def fetchval(self, query, *args):
        if "acct_wait_since IS NOT NULL" in query:
            return self.waiting
        return 0


@pytest.mark.asyncio
async def test_a_waiting_operation_gets_its_share(monkeypatch):
    from services import op_worker

    released: list[list[int]] = []

    async def _release(ids):
        released.append(sorted(int(i) for i in ids))

    monkeypatch.setattr(op_worker, "_db_pool", _Pool(waiting=1))
    monkeypatch.setattr(op_worker, "release_accounts", _release)
    held = [{"id": i} for i in (1, 2, 3, 4)]

    kept = await op_worker._rebalance_claim(555, 77, held)

    assert len(kept) == 2, (
        f"отдали не половину флота при одном ждущем, а {4 - len(kept)}: "
        "ждущая операция так и не стартует")
    assert released == [[3, 4]], "отданные аккаунты не вернулись в пул"


@pytest.mark.asyncio
async def test_nobody_waiting_means_nothing_is_given_back(monkeypatch):
    """Самопроверка: в одиночку операция работает всем флотом."""
    from services import op_worker

    monkeypatch.setattr(op_worker, "_db_pool", _Pool(waiting=0))
    held = [{"id": i} for i in (1, 2, 3, 4)]
    assert await op_worker._rebalance_claim(555, 77, held) is held


# ── Где дележ НЕ уместен ─────────────────────────────────────────────────────

# Исполнители, у которых работа размножена по аккаунтам или привязана к
# конкретному аккаунту: отданный аккаунт свою работу не сделает НИКОГДА, и
# владелец получит меньше, чем просил, а не позже.
#   * вступление/выход — единица работы это пара (аккаунт, ссылка), каждый
#     аккаунт проходит ВЕСЬ список (см. completed_account_targets);
#   * публикация по своим каналам — канал умеет публиковать только тот
#     аккаунт, который им админит.
_WORK_IS_NOT_DIVIDED = (
    "_exec_bulk_join_inner",
    "_exec_bulk_leave",
    "_exec_mass_publish",
    "_exec_bulk_post_chans",
)


@pytest.mark.parametrize("name", _WORK_IS_NOT_DIVIDED)
def test_the_fleet_is_not_given_back_where_work_is_not_divided(name):
    """Иначе «честный дележ» молча урезал бы саму работу операции."""
    src = ast.unparse(_executor(name))
    assert "_rebalance_claim(" not in src, (
        f"{name} отдаёт аккаунты посреди прогона, а его работа по аккаунтам не "
        "делится: отданный аккаунт свою часть не сделает вообще. Справедливость "
        "для таких типов — просить меньше при захвате, а не отдавать на ходу")


# ── Отданное нельзя освобождать повторно ─────────────────────────────────────

def test_the_giver_does_not_release_what_it_gave_away():
    """Двойное освобождение снимает аренду с ЧУЖОЙ живой сессии.

    `_db_release` сверяет владельца аренды по ВОРКЕРУ, а не по операции: внутри
    одного процесса снятие аренды с аккаунта, который уже взяла соседняя
    операция, пройдёт успешно. Дальше аккаунт выглядит свободным, его законно
    берёт третий — и одна auth-key сессия коннектится из двух мест. Это
    AUTH_KEY_DUPLICATED, самая дорогая поломка продукта.

    Поэтому исполнитель, который отдаёт аккаунты на ходу, обязан освобождать не
    список «как было при захвате», а то, что держит СЕЙЧАС. (Массовый инвайт
    своего release в finally не имеет вовсе — за него это делает общий
    `release_operation_accounts(op_id)`, который читает актуальный набор.)
    """
    fn = _executor("_exec_bulk_dm_adhoc")
    releases = []
    for node in ast.walk(fn):
        if not (isinstance(node, ast.Try) and node.finalbody):
            continue
        for stmt in node.finalbody:
            for call in ast.walk(stmt):
                if (isinstance(call, ast.Call)
                        and ast.unparse(call.func).endswith("release_accounts")
                        and call.args):
                    releases.append(ast.unparse(call.args[0]))
    assert releases, (
        "рассылка больше не освобождает флот в finally — проверьте, кто это "
        "делает теперь, и поправьте проверку")
    for arg in releases:
        assert "claimed_ids" not in arg, (
            "в finally освобождается список захвата: отданные дележом аккаунты "
            "уже у другой операции, и это снятие аренды с её живой сессии "
            f"(AUTH_KEY_DUPLICATED). Освобождать нужно текущий набор: {arg}")
        assert "_held_ids" in arg, (
            f"непонятно, что освобождается ({arg}) — проверка смотрит не туда")

    # И набор обязан уменьшаться там же, где отдаются аккаунты.
    src = ast.unparse(fn)
    at = src.index("_rebalance_claim")
    after = src[at:at + 600]
    assert "_held_ids" in after, (
        "дележ не вычёркивает отданные аккаунты из набора на освобождение — "
        "finally снимет аренду с чужой сессии")
