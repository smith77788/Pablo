"""Отмена операции сильнее повтора, а плановый рестарт не съедает живучесть.

ДВА КЛАССА, КОТОРЫЕ ЭТОТ ФАЙЛ ДЕРЖИТ ЗАКРЫТЫМИ.

1. ОТМЕНА МОЛЧА ОТМЕНЯЛАСЬ. Успешный путь `_run_op_task` давно пишет статус с
   защитой `status NOT IN (терминальные)`, а ПЯТЬ путей возврата операции в
   очередь — нет: `_maybe_requeue`, `_defer_op_for_flood`,
   `_requeue_op_no_accounts`, `_release_op_for_circuit` и провальная ветка
   `_run_op_task` писали `WHERE id=$1`. Владелец нажимал «Отменить», операция в
   этот момент ловила флуд или сетевую ошибку — и её статус переписывался
   обратно в `pending`. Воркер подхватывал её заново, и массовая операция шла
   вторым кругом по тем же аккаунтам после явного «стоп».

2. ПЛАНОВЫЙ РЕСТАРТ СЧИТАЛСЯ ПАДЕНИЕМ. Railway шлёт SIGTERM на каждом деплое, а
   процесс закрывал пул поверх работающих операций. Они оставались в 'running',
   и на старте `_reset_stale_running` тратил на них бюджет живучести
   (`revive_count`), предназначенный для операций, которые РОНЯЮТ воркер. Три
   деплоя за время одной многочасовой рассылки — и здоровая операция падала в
   'failed'. Заодно аренда аккаунтов не снималась, и флот стоял до истечения
   TTL (15 минут): `_WORKER_ID` содержит свежий uuid4, поэтому ветка «аренда
   наша собственная» после рестарта не срабатывает никогда.
"""
from __future__ import annotations

import ast
import os
import re

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OP_WORKER = os.path.join(ROOT, "services", "op_worker.py")


def _source() -> str:
    with open(OP_WORKER, encoding="utf-8") as f:
        return f.read()


# ── Храповик: ни одна запись статуса не идёт мимо защиты ────────────────────

# This source tripwire is intentionally not a SQL parser. It examines a single
# SQL expression, not neighbouring Python code, and accepts the two lock shapes
# used by this worker only when it can prove that they select the written row.
def _sql_parts(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return (node.value,)
    if isinstance(node, ast.FormattedValue):
        return ("{" + ast.unparse(node.value) + "}",)
    if isinstance(node, ast.IfExp):
        return _sql_parts(node.body) + _sql_parts(node.orelse)
    if isinstance(node, (ast.JoinedStr, ast.BinOp)):
        if isinstance(node, ast.BinOp) and not isinstance(node.op, ast.Add):
            return ("{}",)
        children = node.values if isinstance(node, ast.JoinedStr) else (node.left, node.right)
        out = ("",)
        for part in children:
            out = tuple(a + b for a in out for b in _sql_parts(part))
        return out
    return ("{" + ast.unparse(node) + "}",)


def _sql_tokens(sql):
    pattern = r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|/\*[\s\S]*?\*/|--[^\n]*|\{[^{}]*\}|\$\d+|\w+|[^\s]"
    return [m.group().lower() for m in re.finditer(pattern, sql)
            if not m.group().startswith(("--", "/*"))]


def _at_level(tokens, names):
    depth = 0
    for i, token in enumerate(tokens):
        if depth == 0 and token in names:
            yield i
        depth += (token == "(") - (token == ")")


# Existing optional suffixes append extra AND predicates or a RETURNING
# clause; they are never the reason a write is accepted as guarded.
_RESTRICTIVE_SUFFIXES = {"{fence}", "{finish_fence}", "{claim_write}",
                         "{project_fence}", "{_failure_fence}",
                         "{_private_factory_running_admission}"}


def _has_status_guard(tokens, column=("status",)):
    if tokens and tokens[-1] in _RESTRICTIVE_SUFFIXES:
        tokens = tokens[:-1]
    while (tokens and tokens[0] == "(" and tokens[-1] == ")"
           and not list(_at_level(tokens[1:-1], {")"}))):
        tokens = tokens[1:-1]
    for op, combine in (("or", all), ("and", any)):
        breaks = list(_at_level(tokens, {op}))
        if breaks:
            bounds = [-1, *breaks, len(tokens)]
            return combine(_has_status_guard(tokens[i+1:j], column)
                           for i, j in zip(bounds, bounds[1:]))
    n = len(column)
    if tuple(tokens[:n]) != column:
        return False
    tail = tokens[n:]
    return (tail == ["not", "in", "{op_status.sql_terminal_list()}"]
            or (len(tail) == 2 and tail[0] == "="
                and tail[1] in {"'running'", "'pending'", "'cancelled'", "'failed'"}))


def _locked_claim(before, where):
    if where != _sql_tokens("id IN (SELECT id FROM picked)"):
        return False
    head = _sql_tokens("picked AS (SELECT oq.id FROM operation_queue oq")
    start = next((i for i in range(len(before)) if before[i:i+len(head)] == head), -1)
    if start < 0 or before[-1:] != [")"]:
        return False
    picked = before[start+len(head):-1]
    tail = _sql_tokens("FOR UPDATE OF oq SKIP LOCKED")
    if picked[-len(tail):] != tail or list(_at_level(picked, {"union", "intersect", "except"})):
        return False
    a = next(_at_level(picked, {"where"}), -1)
    b = next(_at_level(picked, {"order", "limit", "for"}), len(picked))
    predicate = picked[a+1:b]
    # Prove pending, not merely one of the other allowed guarded transitions.
    return (a >= 0 and b > a
            and not list(_at_level(predicate, {"or"}))
            and predicate[:5] == _sql_tokens("oq.status='pending'")
            and (len(predicate) == 5 or predicate[5] == "and"))


def _locked_project_writes(tree):
    """Explicit same-connection transaction + lock + truthy fetched row."""
    accepted = set()
    required = _sql_tokens("""select pause_requested,requires_approval,scheduled_for>now() as deferred
        from operation_queue where id=$1 and owner_id=$2 and claimed_by=$3 and started_at=$4
        and status='running' and op_type='deploy_network' for update""")
    for fn in tree.body:
        if not isinstance(fn, ast.AsyncFunctionDef) or fn.name != "_project_effect_gate":
            continue
        for cm in ast.walk(fn):
            if not isinstance(cm, ast.AsyncWith) or len(cm.items) != 2 or len(cm.body) != 2:
                continue
            acquire, tx = cm.items
            if (not isinstance(acquire.optional_vars, ast.Name)
                    or acquire.optional_vars.id != "conn"
                    or ast.unparse(acquire.context_expr) != "pool.acquire(timeout=1.0)"
                    or ast.unparse(tx.context_expr) != "conn.transaction()"):
                continue
            assign, branch = cm.body
            if (not isinstance(assign, ast.Assign) or len(assign.targets) != 1
                    or ast.unparse(assign.targets[0]) != "current"
                    or not isinstance(assign.value, ast.Await)
                    or not isinstance(read := assign.value.value, ast.Call)
                    or ast.unparse(read.func) != "conn.fetchrow"
                    or not read.args or _sql_tokens(_sql_parts(read.args[0])[0]) != required
                    or [ast.unparse(x) for x in read.args[1:]] != ["op_id", "owner_id", "_WORKER_ID", "claimed_at"]
                    or not isinstance(branch, ast.If) or ast.unparse(branch.test) != "current"):
                continue
            for stmt in branch.body:
                if (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Await)
                        and isinstance(call := stmt.value.value, ast.Call)
                        and ast.unparse(call.func) == "conn.execute" and len(call.args) == 3
                        and ast.unparse(call.args[1]) == "op_id"
                        and _sql_tokens(_sql_parts(call.args[0])[0]) == _sql_tokens(
                            "UPDATE operation_queue SET status=$2,started_at=NULL,claimed_by=NULL WHERE id=$1")):
                    accepted.add(call.args[0])
    return accepted


def _scan_status_writes(src):
    tree = ast.parse(src)
    project = _locked_project_writes(tree)
    sites, offenders = set(), set()
    update_lines = {i for i, line in enumerate(src.splitlines(), 1)
                    if re.search(r"\bupdate\b", line, re.I)}
    for node in ast.walk(tree):
        leaves = node.args if isinstance(node, ast.Call) else [node.value] if isinstance(node, ast.Assign) else []
        for expr in leaves:
            if not any(expr.lineno <= i <= expr.end_lineno for i in update_lines):
                continue
            for sql in _sql_parts(expr):
                if not re.search(r"\bupdate\s+operation_queue\b", sql, re.I):
                    continue
                words = _sql_tokens(sql)
                for i in range(len(words)-1):
                    if words[i:i+2] != ["update", "operation_queue"]:
                        continue
                    fragment = words[i+2:]
                    set_at = next(_at_level(fragment, {"set", ";", ")"}), -1)
                    if set_at < 0 or fragment[set_at] != "set" or set_at > 2:
                        continue
                    tail = fragment[set_at+1:]
                    end_set = next(_at_level(tail, {"where", "returning", ";", ")"}), len(tail))
                    cols = [0, *(x+1 for x in _at_level(tail[:end_set], {","}))]
                    if not any(tail[x:x+2] == ["status", "="] for x in cols):
                        continue
                    sites.add(expr.lineno)
                    where = []
                    if tail[end_set:end_set+1] == ["where"]:
                        where = tail[end_set+1:]
                        where = where[:next(_at_level(where, {"returning", ";", ")"}), len(where))]
                    alias_tokens = fragment[:set_at]
                    alias = alias_tokens[-1] if alias_tokens else None
                    if not (_has_status_guard(where)
                            or (alias and _has_status_guard(where, (alias, ".", "status")))
                            or _locked_claim(words[:i], where) or expr in project):
                        offenders.add(expr.lineno)
    return sites, offenders


def test_no_status_write_without_terminal_guard():
    _, offenders = _scan_status_writes(_source())
    assert not offenders, f"записи статуса без защиты от терминального: строки {sorted(offenders)}"


def test_the_guard_detector_actually_sees_status_writes():
    sites, _ = _scan_status_writes(_source())
    assert len(sites) >= 25, f"детектор нашёл лишь {len(sites)} записей статуса"


@pytest.mark.parametrize("tail", ["id=$1", "id=$1 -- AND status='running'",
                                  "id=$1 OR status='running'", "id=$1 AND other.status='running'",
                                  "id=$1 AND status='running' IS NOT TRUE"])
def test_the_guard_detector_flags_a_bare_status_write(tail):
    src = f'db.execute("UPDATE operation_queue SET status=\'pending\' WHERE {tail}", op_id)'
    assert _scan_status_writes(src) == ({1}, {1})


def test_scanner_requires_the_actual_claim_lock():
    src = _source()
    assert "FOR UPDATE OF oq SKIP LOCKED" in src
    for bad in ("/* FOR UPDATE OF oq SKIP LOCKED */", "FOR UPDATE OF candidates SKIP LOCKED"):
        assert _scan_status_writes(src.replace("FOR UPDATE OF oq SKIP LOCKED", bad, 1))[1]


def test_scanner_requires_project_row_lock_inside_matching_transaction():
    src = _source()
    lock = "AND status='running' AND op_type='deploy_network' FOR UPDATE"
    assert lock in src
    assert _scan_status_writes(src.replace(lock, lock.removesuffix("FOR UPDATE") + "-- FOR UPDATE", 1))[1]
    assert _scan_status_writes(src.replace("async with pool.acquire(timeout=1.0) as conn, conn.transaction():\n            current",
                                           "async with pool.acquire(timeout=1.0) as conn:\n            current", 1))[1]


# ── Поведение: повтор не воскрешает отменённую операцию ─────────────────────

class _Pool:
    """Пул, который отвечает «ноль строк» на UPDATE — как при отменённой операции."""

    def __init__(self, execute_val="UPDATE 0", row=None):
        self.execute_val = execute_val
        self.row = row if row is not None else {"retry_count": 0, "max_retries": 3}
        self.queries: list[str] = []

    async def fetchrow(self, query, *args):
        self.queries.append(query)
        return self.row

    async def fetch(self, query, *args):
        self.queries.append(query)
        return []

    async def execute(self, query, *args):
        self.queries.append(query)
        return self.execute_val


@pytest.mark.asyncio
async def test_retry_refuses_to_requeue_cancelled_operation():
    from services import op_worker

    pool = _Pool(execute_val="UPDATE 0")
    requeued = await op_worker._maybe_requeue(
        pool, 42, ConnectionError("сеть отвалилась"), {}, "mass_publish"
    )
    assert requeued is False, (
        "повтор отчитался «операция поставлена», хотя UPDATE не тронул ни одной "
        "строки — отменённая операция считалась бы возвращённой в очередь"
    )
    update = [q for q in pool.queries if "UPDATE operation_queue" in q]
    assert update, "повтор не пытался обновить очередь вовсе"
    assert "status NOT IN" in update[0], "у повтора нет защиты от терминального статуса"


@pytest.mark.asyncio
async def test_retry_still_works_for_live_operation():
    """Защита не должна ломать обычный повтор живой операции."""
    from services import op_worker

    pool = _Pool(execute_val="UPDATE 1")
    requeued = await op_worker._maybe_requeue(
        pool, 42, ConnectionError("сеть отвалилась"), {}, "mass_publish"
    )
    assert requeued is True


@pytest.mark.asyncio
async def test_fatal_error_is_not_requeued():
    """Контрольный случай: фатальную ошибку повторять по-прежнему нельзя."""
    from services import op_worker

    pool = _Pool(execute_val="UPDATE 1")
    assert await op_worker._maybe_requeue(
        pool, 42, RuntimeError("AUTH_KEY_UNREGISTERED"), {}, "mass_publish"
    ) is False


# ── Поведение: плановая остановка ───────────────────────────────────────────

@pytest.fixture
def retiring_worker(monkeypatch, request):
    """A test shutdown must not retire the suite's shared worker identity."""
    from services import op_worker, replica_guard

    worker_id = f"fixture-shutdown-{request.node.name}"
    assert worker_id not in replica_guard._local_lease_windows
    monkeypatch.setattr(op_worker, "_WORKER_ID", worker_id)
    monkeypatch.setattr(op_worker, "_shutting_down", False)
    monkeypatch.setattr(op_worker, "_db_pool", op_worker._db_pool)
    monkeypatch.setattr(op_worker, "_active_op_ids", set())
    monkeypatch.setattr(op_worker, "_active_op_tasks", set())
    monkeypatch.setattr(op_worker, "_accounts_in_use", set())
    try:
        yield worker_id
    finally:
        # Only the synthetic process is retired; never reset another worker.
        replica_guard._local_lease_windows.pop(worker_id, None)


@pytest.mark.asyncio
async def test_shutdown_requeues_own_ops_without_spending_revive_budget(retiring_worker):
    from services import op_worker

    pool = _Pool(execute_val="UPDATE 2")
    async with op_worker._active_lock:
        op_worker._active_op_ids.update({7, 8})
    try:
        res = await op_worker.shutdown(pool, grace_s=0)
    finally:
        async with op_worker._active_lock:
            op_worker._active_op_ids.clear()
        op_worker._shutting_down = False

    assert res["requeued"] == 2
    update = [q for q in pool.queries if "UPDATE operation_queue" in q]
    assert update, "остановка не вернула операции в очередь — они осели бы сиротами"
    q = update[0]
    assert "status='pending'" in q
    assert "status='running'" in q, (
        "остановка обязана трогать только 'running' — иначе перепишет уже "
        "завершённую или отменённую операцию"
    )
    assert "revive_count" not in q, (
        "плановый рестарт списал бюджет живучести: три деплоя подряд убили бы "
        "здоровую многочасовую операцию"
    )


@pytest.mark.asyncio
async def test_shutdown_releases_leases_instead_of_waiting_for_ttl(retiring_worker):
    from services import op_worker

    pool = _Pool(execute_val="UPDATE 1")
    op_worker.init_op_worker_pool(pool)
    async with op_worker._accounts_lock:
        op_worker._accounts_in_use.update({101, 102, 103})
    try:
        res = await op_worker.shutdown(pool, grace_s=0)
    finally:
        async with op_worker._accounts_lock:
            op_worker._accounts_in_use.clear()
        op_worker._shutting_down = False
        op_worker._db_pool = None

    assert res["released"] == 3
    released = [q for q in pool.queries if "in_operation   = FALSE" in q or "in_operation = FALSE" in q]
    assert released, (
        "аренда не снята — после каждого деплоя флот простаивал бы до истечения "
        "TTL, а операции упирались в «нет свободных аккаунтов»"
    )
    assert "op_lease_owner" in released[0], "снимаем чужие аренды — это чужие живые сессии"


@pytest.mark.asyncio
async def test_shutdown_stops_the_poller_from_taking_new_work(retiring_worker):
    from services import op_worker

    pool = _Pool(execute_val="UPDATE 0")
    await op_worker.shutdown(pool, grace_s=0)
    try:
        assert op_worker._shutting_down is True
        window = op_worker._rguard._local_lease_windows[retiring_worker]
        assert window.closing and window.retired
        pool.queries.clear()
        await op_worker._process_pending(pool, object())
        assert not pool.queries, (
            "поллер взял операцию в 'running' на выходе процесса — она осталась бы "
            "сиротой и потратила бы единицу бюджета живучести ни за что"
        )
    finally:
        op_worker._shutting_down = False


def test_main_calls_shutdown_before_closing_the_pool():
    """Уборка по закрытому пулу — это отсутствие уборки.

    Проверяем ВЫЗОВ и его место, а не точный текст аргументов: раньше здесь
    стояло дословное `op_worker.shutdown(pool)`, и появление именованного
    аргумента (`bot=` для последнего слива защитных тревог) красило тест,
    ничего не сломав. Смысл теста — порядок относительно `pool.close()`.
    """
    with open(os.path.join(ROOT, "main.py"), encoding="utf-8") as f:
        src = f.read()
    call = "op_worker.shutdown(pool"
    assert call in src, "main не сворачивает воркер операций"
    assert src.index(call) < src.index("await pool.close()"), (
        "shutdown вызывается после закрытия пула — уборка не выполнится"
    )
