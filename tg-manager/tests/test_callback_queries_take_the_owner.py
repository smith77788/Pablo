"""Каждый запрос бота, берущий id из КНОПКИ, обязан брать и владельца.

Расширение `test_callback_ids_are_scoped` со стороны охвата. Тот сторож держал
ровно одну таблицу — `tg_accounts` — и ровно одну форму (чтение по голому
`id=$1`). Этот обходит ВСЕ хендлеры `bot/handlers/*` и ВСЕ owner-таблицы, и
проверяет КАЖДЫЙ запрос отдельно, как это делает для mini-app сторож
`test_every_query_with_an_url_id_takes_the_owner`.

ПОЧЕМУ ЭТО НУЖНО. `callback_data` целиком контролирует тот, кто нажимает: у
каждого пользователя продукта свой MTProto-клиент, и кнопку с любым
`account_id`/`bot_id`/`op_id`/`plan_id` он шлёт напрямую, не открывая интерфейс.
Поэтому id из кнопки — это ввод клиента, а не доказательство владения. На
2026-12-09 ВСЕ такие запросы в боте закрыты (проверено руками по ~30 хендлерам);
этот тест фиксирует состояние ратчетом, чтобы следующий хендлер не завёл дыру,
которую прежний сторож (одна таблица) не увидел бы.

ЧТО СЧИТАЕТСЯ ЗАЩИТОЙ (те же законные формы, что у mini-app-сторожа):
  1. сам запрос берёт владельца — колонка владельца в SQL И значение владельца
     в аргументах (`WHERE id=$1 AND owner_id=$2`, `... AND added_by=$2`);
  2. ВЫШЕ в хендлере стоит «калитка»: вызов (запрос или помощник вроде
     `db.get_bot(pool, bot_id, uid)`, `get_ecosystem(pool, eco_id, uid)`) с
     id из кнопки И владельцем, результат которого проверяется с РАННИМ
     ВОЗВРАТОМ при чужом id (`if not row: return`, `if label is None: return`,
     `if not op or op["owner_id"] != uid: return`). После такой калитки чужой
     id до остальных запросов не доходит — так закрыт parent/child
     (`DELETE ... WHERE id=$1 AND funnel_id=$2` после `_get_funnel`).

Владельцем считается `callback.from_user.id` (actor) и переменные, в которые он
записан (`owner_id = callback.from_user.id`, `user_id = ...`), а также
owner-колонки в тексте SQL (`owner_id`, `added_by`, `user_id`, `owner`).

ПРОБНИК. Измеритель обязан видеть заведомо плохой хендлер и не трогать хорошие —
иначе он однажды начнёт «проходить» просто потому, что сломался. Детектор,
дающий десятки находок в зрелом коде, почти всегда сломан (урок соседнего
сторожа: 0 -> 28 -> 11 -> 0); поэтому правильность держат пробники ниже.
"""
from __future__ import annotations

import ast
import os
import re

CALLS = {"fetch", "fetchrow", "fetchval", "execute"}
HELPERS = {"_safe_fetch", "_safe_fetchrow", "_safe_fetchval", "_safe_count"}
# Имя переменной владельца. callback.from_user.id ловится отдельно как атрибут.
OWNER_NAMES = {"owner_id", "user_id", "uid", "owner", "actor_id"}
# Owner-колонки в тексте SQL: запрос, несущий владельца прямо в условии.
OWNER_COLS = re.compile(r"\b(owner_id|added_by|user_id|owner)\s*=\s*\$", re.IGNORECASE)
# Публичные/общие по замыслу таблицы — без владельца. Это НЕ личные данные:
# кэш публичных Telegram-сущностей (дата регистрации канала/юзера по его id)
# общий для всех, у него нет owner-колонки (schema_v91: reg_check_cache —
# PRIMARY KEY (entity_id, entity_type), поле checked_by лишь помечает, кто
# последним проверил). Читать его по entity_id — не межпользовательская утечка.
PUBLIC_TABLES = {"reg_check_cache"}
_FROM_RX = re.compile(r"\bFROM\s+([a-z_][a-z0-9_]*)", re.IGNORECASE)


def _is_query_call(call: ast.Call) -> bool:
    if isinstance(call.func, ast.Attribute) and call.func.attr in CALLS:
        return True
    return isinstance(call.func, ast.Name) and call.func.id in HELPERS


def _from_user_id(node: ast.AST) -> bool:
    """Выражение `*.from_user.id` — владелец-актор, не из кнопки."""
    return (isinstance(node, ast.Attribute) and node.attr == "id"
            and isinstance(node.value, ast.Attribute)
            and node.value.attr == "from_user")


def _cb_attr_field(node: ast.AST) -> str | None:
    """`callback_data.X` / `cb.X` → 'X', иначе None."""
    if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
            and node.value.id in {"callback_data", "cb"}):
        return node.attr
    return None


def _sql_first_arg(call: ast.Call) -> str:
    if not call.args:
        return ""
    a = call.args[0]
    if isinstance(a, ast.Constant) and isinstance(a.value, str):
        return a.value
    if isinstance(a, ast.JoinedStr):
        return "".join(v.value for v in a.values
                       if isinstance(v, ast.Constant) and isinstance(v.value, str))
    return ""


def _has_owner(call: ast.Call) -> bool:
    for a in call.args:
        if isinstance(a, ast.Name) and a.id in OWNER_NAMES:
            return True
        if _from_user_id(a):
            return True
    return bool(OWNER_COLS.search(_sql_first_arg(call)))


def _is_id_name(name: str) -> bool:
    """Идентификатор записи — поле, оканчивающееся на 'id' (acc_id, bot_id,
    op_id, cid, sid…). Вторичные фильтры (tag, keyword, slug, cluster_name,
    plan-тариф) строкой записи не выбирают и всегда идут вместе с владельцем —
    они не id из кнопки в смысле этого сторожа."""
    return name.lower().endswith("id")


def _has_id(call: ast.Call, id_vars: set[str], id_fields: set[str]) -> bool:
    for a in call.args:
        if isinstance(a, ast.Name) and a.id in id_vars:
            return True
        if _cb_attr_field(a) in id_fields:
            return True
    return False


def _cb_ids(fn: ast.AST, src: str) -> tuple[set[str], set[str]]:
    """(id-переменные, id-поля). Поля — `callback_data.X`/`cb.X` c именем на
    'id', используемые где угодно. Переменные — Name, в которые записали
    значение из callback_data/cb, с именем на 'id' (сюда же `int(cb.extra)`)."""
    id_fields = {f for node in ast.walk(fn)
                 if (f := _cb_attr_field(node)) and _is_id_name(f)}
    id_vars: set[str] = set()
    for n in ast.walk(fn):
        if not isinstance(n, ast.Assign):
            continue
        seg = ast.get_source_segment(src, n.value) or ""
        if not re.search(r"\bcallback_data\.\w+|\bcb\.\w+", seg):
            continue
        for t in n.targets:
            if isinstance(t, ast.Name) and _is_id_name(t.id):
                id_vars.add(t.id)
    return id_vars, id_fields


def _gate_line(fn: ast.AST, id_vars: set[str],
               id_fields: set[str]) -> tuple[int | None, set[int]]:
    """(строка самой ранней калитки, строки запросов самой калитки).

    Второе — запросы, которые калитка-сравнение ИСПОЛЬЗУЕТ для проверки
    (`op = fetchrow("SELECT owner_id ... WHERE id=$1", op_id)` перед
    `if op["owner_id"] != from_user.id: return`). Такой запрос владельца в
    аргументах не несёт — он его ДОСТаёт, поэтому из находок исключается по
    имени, в которое пишет; иначе калитка ловила бы саму себя.
    """
    gates: list[int] = []
    exempt: set[int] = set()
    # Карта: имя → строки запросов, присвоенных этому имени.
    assigned: dict[str, set[int]] = {}
    for node in ast.walk(fn):
        if not isinstance(node, ast.Assign):
            continue
        value = node.value.value if isinstance(node.value, ast.Await) else node.value
        if isinstance(value, ast.Call) and _is_query_call(value):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    assigned.setdefault(t.id, set()).add(value.lineno)
    # Форма 1: `held = <вызов с id и владельцем>` + `if <...held...>: return`.
    for node in ast.walk(fn):
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        value = node.value
        if isinstance(value, ast.Await):
            value = value.value
        if not isinstance(value, ast.Call):
            continue
        if not (_has_id(value, id_vars, id_fields) and _has_owner(value)):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        held = {t.id for t in targets if isinstance(t, ast.Name)}
        if not held:
            continue
        for check in ast.walk(fn):
            if not isinstance(check, ast.If):
                continue
            names = {n.id for n in ast.walk(check.test) if isinstance(n, ast.Name)}
            if not (names & held):
                continue
            if any(isinstance(b, ast.Return) for b in check.body):
                gates.append(node.lineno)
                break
    # Форма 2: калитка прямо в условии — `if not await helper(id, uid): return`.
    for check in ast.walk(fn):
        if not isinstance(check, ast.If):
            continue
        if not any(isinstance(b, ast.Return) for b in check.body):
            continue
        for call in ast.walk(check.test):
            if (isinstance(call, ast.Call) and _has_id(call, id_vars, id_fields)
                    and _has_owner(call)):
                gates.append(check.lineno)
                break
    # Форма 3: сравнение владельца с актором — `if ... != callback.from_user.id:
    # return`. Сам запрос калитки владельца в аргументах не несёт (owner_id он
    # ДОСТаёт в SELECT), поэтому его опознаёт именно сравнение. Так закрыт
    # approval_flow: `op = fetchrow("SELECT owner_id ... WHERE id=$1", op_id)`
    # и `if not op or op["owner_id"] != callback.from_user.id: return`.
    for check in ast.walk(fn):
        if not isinstance(check, ast.If):
            continue
        if not any(isinstance(b, ast.Return) for b in check.body):
            continue
        if any(_from_user_id(n) for n in ast.walk(check.test)):
            gates.append(check.lineno)
            for n in ast.walk(check.test):
                if isinstance(n, ast.Name) and n.id in assigned:
                    exempt |= assigned[n.id]
    return (min(gates) if gates else None), exempt


def unscoped_calls(path: str) -> list[tuple[str, int, str]]:
    src = open(path, encoding="utf-8").read()
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []
    bad = []
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        id_vars, id_fields = _cb_ids(fn, src)
        if not (id_vars or id_fields):
            continue
        gate, exempt = _gate_line(fn, id_vars, id_fields)
        for call in ast.walk(fn):
            if not (isinstance(call, ast.Call) and _is_query_call(call)):
                continue
            if not _has_id(call, id_vars, id_fields) or _has_owner(call):
                continue
            if call.lineno in exempt:
                continue
            table = _FROM_RX.search(_sql_first_arg(call))
            if table and table.group(1).lower() in PUBLIC_TABLES:
                continue
            if gate is not None and call.lineno > gate:
                continue
            bad.append((path, call.lineno, fn.name))
    return bad


_PROBE = '''
async def probe_bad_bare_id(callback, callback_data, pool):
    """Голый id из кнопки, никакой калитки — это находка."""
    bot_id = callback_data.bot_id
    return await pool.fetch("SELECT * FROM bot_users WHERE bot_id=$1", bot_id)


async def probe_scoped_in_the_query(callback, callback_data, pool):
    plan = callback_data.plan_id
    return await pool.fetch(
        "SELECT * FROM plans WHERE id=$1 AND owner_id=$2", plan, callback.from_user.id)


async def probe_gate_by_helper(callback, callback_data, pool):
    """Калитка помощником: так закрыты db.get_bot / get_ecosystem."""
    bot_id = callback_data.bot_id
    row = await db.get_bot(pool, bot_id, callback.from_user.id)
    if not row:
        return
    return await pool.fetch("SELECT COUNT(*) FROM bot_users WHERE bot_id=$1", bot_id)


async def probe_gate_by_label_is_none(callback, callback_data, pool):
    """Калитка, где ранний возврат — сравнение `is None`."""
    acc_id = callback_data.account_id
    label = await db.get_account_label(pool, acc_id, callback.from_user.id)
    if label is None:
        return
    return await pool.fetch("SELECT * FROM warmup_log WHERE acc_id=$1", acc_id)


async def probe_gate_by_owner_compare(callback, callback_data, pool):
    """Калитка сравнением: запрос достаёт owner_id, хендлер сверяет с актором."""
    op_id = callback_data.op_id
    op = await pool.fetchrow(
        "SELECT owner_id FROM operation_queue WHERE id=$1", op_id)
    if not op or op["owner_id"] != callback.from_user.id:
        return
    return await pool.fetch("SELECT * FROM operation_log WHERE op_id=$1", op_id)


async def probe_parent_scoped_after_gate(callback, callback_data, pool):
    """parent/child: калитка по родителю, ребёнок скоупится родителем."""
    fid = callback_data.funnel_id
    sid = callback_data.step_id
    funnel = await db.get_funnel(pool, fid, callback.from_user.id)
    if not funnel:
        return
    return await pool.execute(
        "DELETE FROM funnel_steps WHERE id=$1 AND funnel_id=$2", sid, fid)


async def probe_owner_in_var(callback, callback_data, pool):
    """Владелец в переменной, не в from_user напрямую."""
    owner_id = callback.from_user.id
    bot_id = callback_data.bot_id
    return await pool.fetch(
        "SELECT 1 FROM managed_bots WHERE bot_id=$1 AND added_by=$2", bot_id, owner_id)
'''


def test_the_probe_sees_a_bad_handler_and_spares_the_good_ones(tmp_path):
    p = tmp_path / "probe.py"
    p.write_text(_PROBE, encoding="utf-8")
    got = {name for _, _, name in unscoped_calls(str(p))}
    assert got == {"probe_bad_bare_id"}, f"измеритель видит не то: {sorted(got)}"


def test_no_callback_query_reads_by_a_button_id_without_the_owner():
    bad = []
    base = os.path.join("bot", "handlers")
    for root, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        for f in sorted(files):
            if f.endswith(".py"):
                bad += unscoped_calls(os.path.join(root, f))
    assert not bad, (
        "запрос бота берёт id из кнопки и не берёт владельца:\n  "
        + "\n  ".join(f"{p}:{ln} ({fn})" for p, ln, fn in bad)
        + "\nЛибо допишите владельца в сам запрос, либо поставьте выше калитку "
          "с ранним возвратом (db.get_bot / get_ecosystem / WHERE ... AND owner_id=$N)."
    )
