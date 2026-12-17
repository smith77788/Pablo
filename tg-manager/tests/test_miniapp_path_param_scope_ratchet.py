"""Храповик: хендлер, берущий значение ИЗВНЕ, обязан скоупить запрос по владельцу.

Самый дорогой класс бага мультиарендного продукта. `/api/miniapp/account/{id}`
без `owner_id` — это не «неточность выборки», а выдача чужого аккаунта любому
авторизованному пользователю, который подставит соседний id. Репозиторий это
уже переживал дважды: `/team/members` отдавал весь `platform_users`, а `/audit` —
операции всех владельцев (см. `tests/test_miniapp_tenant_scope.py`). Те две дыры
закрыты точечными тестами; здесь замораживается ВЕСЬ класс — 172 ручки во
всех файлах `services/mini_app_*.py`.

**Что проверяется.** Функция попадает под проверку, если она одновременно:
читает `request.match_info` (значит, id пришёл извне и не выведен из uid),
делает вызов в БД и содержит SQL-литерал. Такой SQL обязан упоминать колонку
владения (`owner_id`, `added_by`, `created_by`, `user_id`) или `uid`.

**Чего проверка НЕ ловит** (осознанно, чтобы не давать ложных срабатываний):
хендлеры, делегирующие выборку в сервис (`await _nb.get_instance_detail(pool,
uid, nid)`) — SQL в них нет, скоуп обеспечивает сервис. Расширять сюда нельзя
без отдельного разбора: измеритель, дающий десятки находок в зрелом коде, почти
всегда сломан (CLAUDE.md), а этот на момент написания даёт ровно ноль.

**Две половины одного класса.** Внешний id приходит в ручку двумя путями, и
долгое время заморожен был только первый. `request.match_info` — путь
(`/api/miniapp/account/{id}`), и его держит `test_every_path_param_handler_is_owner_scoped`
ниже. Тело запроса — ровно такой же внешний ввод: `data.get("channel_id")`
подставляется клиентом так же свободно, как сегмент пути, и `WHERE
channel_id=$1` без владельца отдаёт чужой канал точно так же. Половина про
тело не проверялась вовсе; измерено — 75 ручек берут значение из тела и ходят в
базу, и все 75 скоуп имеют. Ноль дыр, и именно поэтому это стоит закрепить:
класс самый дорогой в мультиарендном продукте, а дыра в нём не падает, не
краснеет и выглядит работающей ручкой.

Свойство взято ШИРЕ, чем «ключ с `id` в имени»: проверяются ручки, читающие из
тела любое значение. Узкий отбор по именам ключей пропустил бы `WHERE
phone=$1` или `WHERE username=$1` — тот же чужой доступ под другим именем.
Третий раз в этом файле: отбор, названный механизмом, видит одну реализацию
свойства и молчит про остальные.

Проверка идёт по границам функций из AST, а не по окну фиксированной длины:
сдвинулся код — защита не должна выключаться молча.
"""
from __future__ import annotations

import ast
import pathlib
import re

from tests.miniapp_source import api_files

# ВЕСЬ API-слой, а не только монолит. Хендлер, уехавший в
# `services/mini_app_*.py`, по-прежнему берёт id из пути и обязан скоупить
# запрос; храповик, читающий один файл, после каждого выноса охватывал всё
# меньше ручек — и упал бы своей же самопроверкой, а не находкой (так и вышло
# в CI на 89f3fc5: 119 ручек вместо 120 после выноса инвайтов и каналов).
#
# Файлы разбираются ПООТДЕЛЬНОСТИ: склеенный текст — не валидный модуль
# (`from __future__ import annotations` окажется не первым), и `ast.parse`
# на нём падает.
_SOURCES = tuple(p.read_text(encoding="utf-8") for p in api_files())

_DB_CALL = re.compile(
    r"\b(?:fetch|fetchval|fetchrow|execute|executemany"
    r"|_safe_fetch|_safe_count|_safe_fetchrow|_safe_fetchval)\s*\(")
_SQL_VERB = re.compile(r"\b(SELECT|UPDATE|DELETE\s+FROM|INSERT\s+INTO)\b", re.I)
_OWNER = re.compile(r"\b(owner_id|added_by|created_by|user_id|uid)\b", re.I)

# Признанные проверки доступа по id из ПУТИ. Хендлер, который зовёт такую
# проверку и отказывает по её результату, безопасен даже когда в его собственном
# SQL колонки владения нет: owner-скоуп живёт внутри проверки.
#
# Так выглядит `bot_auto_replies`: `_user_can_use_bot(pool, uid, bot_id)` →
# 404, а дальше запрос по bot_id. До свода четырёх дословных копий в один
# помощник скоуп стоял в самом SQL, и храповик его видел; после свода — покраснел
# на правильной правке. Признаём проверку, а не требуем копировать условие в
# каждый запрос.
#
# Список короткий НАМЕРЕННО, каждая запись разобрана поимённо. Добавлять сюда
# можно только fail-closed проверку: ошибка базы обязана ЗАКРЫВАТЬ доступ
# (у `_user_can_use_bot` это `_safe_count`, отдающий 0). Проверка, которая при
# сбое пускает, превратила бы храповик в разрешение на дыру.
#
# Разобранные поимённо (каждая — fail-closed, проверено в
# test_every_gate_really_scopes ниже):
#   _own_funnel      — SELECT ... FROM auto_funnels WHERE id=$1 AND owner_id=$2
#                      через _safe_fetchrow: ошибка базы даёт None → 404.
#   _own_mesh        — то же по content_meshes.
#   _own_experiment  — JOIN managed_bots b ON b.bot_id=e.bot_id AND b.added_by=$2
#                      (у experiments своей колонки владельца нет).
#   get_workspace_role — роль участника из workspace_members; при сбое базы
#                      бросает, хендлер ловит и отдаёт 500, то есть не пускает.
#   _own_cb_community — cb_communities.owner_id=$2 (Конструктор сообществ: все
#                      таблицы cb_* висят на сообществе и своего владельца не
#                      имеют, поэтому скоуп держит калитка с ранним возвратом).
_ACCESS_GATES = ("_user_can_use_bot", "_own_funnel", "_own_mesh",
                 "_own_experiment", "get_workspace_role", "_own_cb_community")

# Чем проверка признаётся настоящей: условием по владельцу или по участию.
_GATE_PROOF = {
    # Условие видимости вынесено в константу _BOTS_VISIBLE_SQL; её содержимое
    # проверяется отдельно, ниже в том же тесте.
    "_user_can_use_bot": ("_BOTS_VISIBLE_SQL",),
    "_own_funnel": ("owner_id",),
    "_own_mesh": ("owner_id",),
    "_own_experiment": ("added_by",),
    "get_workspace_role": ("workspace_members",),
    "_own_cb_community": ("owner_id=$2",),
}


def _str_parts(node: ast.AST, consts: dict[str, str] | None = None) -> list[str]:
    """Постоянные куски строкового выражения, в порядке текста.

    Склейка через `+` — ОДИН запрос, а не два. `retry_operation` собирает его
    из трёх частей (`"SELECT …'error'" + _obus.REAL_TARGET_SQL + ") AS … WHERE
    id=$1 AND owner_id=$2"`), и измеритель, считавший каждый литерал отдельно,
    видел первую часть без `owner_id` и объявлял ручку неотскоупленной. Скоуп
    при этом был на месте — то есть находка была ложной, а цена ложной находки
    в храповике безопасности выше обычной: следующий разбор заносит ручку в
    исключения, и дыра появляется там, где её не было.
    """
    if isinstance(node, ast.Name) and consts and node.id in consts:
        return [consts[node.id]]
    if isinstance(node, ast.Constant):
        return [node.value] if isinstance(node.value, str) else []
    if isinstance(node, ast.JoinedStr):
        out: list[str] = []
        for v in node.values:
            out += _str_parts(v, consts)
        return out
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _str_parts(node.left, consts) + _str_parts(node.right, consts)
    if isinstance(node, ast.FormattedValue):
        return []
    return []


def _sql_constants(src: str) -> dict[str, str]:
    """{имя: SQL} для именованных констант-запросов (`NAME = "SELECT …"`).

    Запрос, положенный в константу и переданный в БД ПО ИМЕНИ
    (`_safe_fetchrow(pool, _SESS_COLS, acc_id, uid)`), литералом в теле ручки
    не виден — ровно тот же класс, что склейка через `+` в `retry_operation`.
    Без резолва имени ручка с верным скоупом в константе (`_SESS_COLS` держит
    `owner_id=$2`) ускользает от суда вовсе — так храповик краснел на
    `account_sessions`/`account_session_close`. Соседние строковые литералы в
    скобках парсер склеивает в один `ast.Constant`, поэтому `_str_parts` берёт
    и их."""
    out: dict[str, str] = {}
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Assign):
            joined = " ".join(_str_parts(node.value))
            if joined and _SQL_VERB.search(joined):
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name):
                        out[tgt.id] = joined
    return out


def _sql_literals(fn: ast.AST, consts: dict[str, str] | None = None) -> list[str]:
    """Все SQL-строки функции — в любых кавычках, включая f-строки (у f-строк
    берём только постоянные куски: имена таблиц и условий живут там), склейки
    через `+` (такая склейка — один запрос, см. `_str_parts`) и запрос,
    переданный по имени константы (`consts`, см. `_sql_constants`)."""
    out: list[str] = []
    consumed: set[int] = set()
    # Сначала склейки: их куски не должны попасть в выдачу поодиночке.
    for n in ast.walk(fn):
        if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add):
            if id(n) in consumed:
                continue
            for inner in ast.walk(n):
                consumed.add(id(inner))
            joined = " ".join(_str_parts(n, consts))
            if joined and _SQL_VERB.search(joined):
                out.append(joined)
    for n in ast.walk(fn):
        if id(n) in consumed:
            continue
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            if _SQL_VERB.search(n.value):
                out.append(n.value)
        elif isinstance(n, ast.JoinedStr):
            joined = " ".join(_str_parts(n))
            if _SQL_VERB.search(joined):
                out.append(joined)
        elif consts and isinstance(n, ast.Name) and n.id in consts:
            out.append(consts[n.id])
    return out


def _reads_path_param(fn: ast.AST) -> bool:
    """`request.match_info[...]` где-то внутри функции — по узлам, а не по
    тексту: `ast.get_source_segment` пересобирает весь 18-тысячестрочный файл
    на каждую из ~700 функций и превращает проверку в минуты."""
    return any(isinstance(n, ast.Attribute) and n.attr == "match_info"
               for n in ast.walk(fn))


def _calls_db(fn: ast.AST) -> bool:
    for n in ast.walk(fn):
        if not isinstance(n, ast.Call):
            continue
        f = n.func
        name = f.attr if isinstance(f, ast.Attribute) else (
            f.id if isinstance(f, ast.Name) else "")
        if name and _DB_CALL.match(name + "("):
            return True
    return False


def _handlers_with_path_param(src: str):
    """(имя, SQL-литералы) для функций «id из пути + поход в БД»."""
    tree = ast.parse(src)
    consts = _sql_constants(src)
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.AsyncFunctionDef, ast.FunctionDef)):
            continue
        if not _reads_path_param(fn) or not _calls_db(fn):
            continue
        stmts = _sql_literals(fn, consts)
        if stmts:
            yield fn.name, stmts


def _calls_access_gate(fn: ast.AST) -> bool:
    """Хендлер проверяет доступ к id из пути признанной проверкой."""
    for n in ast.walk(fn):
        if not isinstance(n, ast.Call):
            continue
        f = n.func
        name = f.attr if isinstance(f, ast.Attribute) else (
            f.id if isinstance(f, ast.Name) else "")
        if name in _ACCESS_GATES:
            return True
    return False


def _unscoped(src: str) -> list[str]:
    tree = ast.parse(src)
    gated = {fn.name for fn in ast.walk(tree)
             if isinstance(fn, (ast.AsyncFunctionDef, ast.FunctionDef))
             and _calls_access_gate(fn)}
    return [name for name, stmts in _handlers_with_path_param(src)
            if name not in gated and not any(_OWNER.search(s) for s in stmts)]


# ── Сам храповик ───────────────────────────────────────────────────────────

_DB_SRC = (pathlib.Path(__file__).resolve().parent.parent
           / "database" / "db.py").read_text(encoding="utf-8")


def _calls_outside_try(gate: str, src: str) -> set[str]:
    """Хендлеры, зовущие проверку не под try (исключение уйдёт мимо отказа)."""
    tree = ast.parse(src)
    bad: set[str] = set()
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.AsyncFunctionDef, ast.FunctionDef)):
            continue
        guarded = set()
        for node in ast.walk(fn):
            if isinstance(node, ast.Try):
                for inner in ast.walk(node):
                    guarded.add(id(inner))
        for node in ast.walk(fn):
            if not isinstance(node, ast.Call):
                continue
            f = node.func
            name = f.attr if isinstance(f, ast.Attribute) else (
                f.id if isinstance(f, ast.Name) else "")
            if name == gate and id(node) not in guarded:
                bad.add(fn.name)
    return bad


def test_every_gate_really_scopes():
    """Список признанных проверок — не лазейка.

    Запись в _ACCESS_GATES снимает требование скоупа с ЦЕЛОГО хендлера, поэтому
    каждая обязана сама спрашивать владельца или участие. Если такую проверку
    однажды выпотрошат — здесь станет красным, а не тихо разрешит всё, что на
    неё сослалось.
    """
    for gate in _ACCESS_GATES:
        body = _any_gate_source(gate) or _gate_source(gate, _DB_SRC)
        assert body, f"проверка {gate} не найдена — список устарел"
        proof = _GATE_PROOF.get(gate, ())
        assert proof, f"для {gate} не записано, чем он скоупит"
        assert any(p in body for p in proof), (
            f"{gate} больше не спрашивает владельца или участие: {body[:160]}")
    # Условие видимости ботов — общее для списка и для проверки доступа.
    m = next((m for m in (
        re.search(r"_BOTS_VISIBLE_SQL\s*=\s*(?:f?\"\"\"|f?[\"'])(.*?)(?:\"\"\"|[\"'])",
                  src, re.DOTALL) for src in _SOURCES) if m), None)
    assert m, "_BOTS_VISIBLE_SQL не найден"
    assert "added_by" in m.group(1), (
        "видимость ботов больше не привязана к владельцу: " + m.group(1)[:200])


def _gate_source(name: str, src: str) -> str:
    """Текст функции целиком — по разбору, а не по отступам.

    Отступы здесь обманывают: у проверки с многострочной сигнатурой первая
    строка тела начинается не там, где кажется, и срез по отступу обрывал
    функцию раньше её условий.
    """
    tree = ast.parse(src)
    for fn in ast.walk(tree):
        if isinstance(fn, (ast.AsyncFunctionDef, ast.FunctionDef)) and fn.name == name:
            return ast.get_source_segment(src, fn) or ""
    return ""


def _any_gate_source(name: str) -> str:
    """Текст проверки в ЛЮБОМ файле API-слоя: проверки тоже переезжают."""
    for src in _SOURCES:
        body = _gate_source(name, src)
        if body:
            return body
    return ""


def _judgeable(fn) -> bool:
    return bool(_reads_path_param(fn) and _calls_db(fn))


def test_no_handler_escapes_judgment_by_the_shape_of_its_sql():
    """Выборка храповика названа способом записи — и это его слепое место.

    Он берёт ручку, только если нашёл в ней SQL-литерал с глаголом. Ручка, у
    которой запрос собран иначе (вся строка в переменной, скоуп в куске без
    глагола), под суд не попадает вовсе — то есть настоящая дыра рядом была бы
    невидима. Сосед на это и указал, когда склейка через `+` спрятала от
    храповика верный скоуп в `retry_operation`.

    Склейку я научил читать как один запрос (`_str_parts`), а это — замер
    остатка: ручек, которые ходят в БД с id из пути и всё равно не дают ни
    одного SQL с глаголом, сейчас ноль. Появится — значит появилось и место,
    которое храповик не судит, и это надо разбирать руками, а не молчать.
    """
    escaped = []
    for src in _SOURCES:
        tree = ast.parse(src)
        consts = _sql_constants(src)
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.AsyncFunctionDef, ast.FunctionDef)):
                continue
            if _judgeable(fn) and not _sql_literals(fn, consts):
                escaped.append(fn.name)
    assert not escaped, (
        "эти ручки берут id из пути и ходят в БД, но храповик их не судит — у "
        "них нет SQL-литерала с глаголом. Разберите каждую руками: скоуп может "
        "отсутствовать, и правило этого не покажет: " + ", ".join(sorted(escaped)))


def test_every_path_param_handler_is_owner_scoped():
    leaks = set()
    for src in _SOURCES:
        leaks |= set(_unscoped(src))
    assert not leaks, (
        "хендлеры берут id из пути и ходят в БД без скоупа по владельцу — "
        f"подстановка чужого id вернёт чужие данные: {sorted(leaks)}"
    )


def test_the_ratchet_actually_covers_the_surface():
    """Если фильтр однажды перестанет находить хендлеры, тест выше станет
    зелёным всегда и защита выключится молча."""
    n = sum(1 for src in _SOURCES for _ in _handlers_with_path_param(src))
    # Порог поднят со 120 до 170: пока храповик читал один файл, он видел
    # 119 ручек из 172 — больше трети поверхности было вне защиты.
    assert n >= 170, f"проверка охватывает лишь {n} хендлеров — фильтр сломался"


# ── Проверка самого измерителя ─────────────────────────────────────────────
# «Детектор, дающий десятки находок в зрелом коде, почти всегда сломан»
# (CLAUDE.md). Убеждаемся на заведомых примерах, что он видит дыру и не
# оговаривает здоровый код — иначе зелёный храповик ничего не значит.

_LEAKY = '''
async def leaky(request):
    aid = int(request.match_info["acc_id"])
    return await pool.fetchrow("SELECT phone, session_str FROM tg_accounts WHERE id=$1", aid)
'''

_SCOPED_DOUBLE = '''
async def ok1(request):
    uid = _get_uid(request)
    aid = int(request.match_info["acc_id"])
    return await pool.fetchrow(
        "SELECT phone FROM tg_accounts WHERE id=$1 AND owner_id=$2", aid, uid)
'''

_SCOPED_SINGLE = """
async def ok2(request):
    uid = _get_uid(request)
    cid = request.match_info['contact_id']
    return await pool.fetch(
        'SELECT * FROM contact_history WHERE contact_id=$1 AND owner_id=$2', cid, uid)
"""

_SCOPED_CREATED_BY = '''
async def ok3(request):
    uid = _get_uid(request)
    sid = int(request.match_info["sch_id"])
    return await pool.fetchrow(
        """UPDATE scheduled_broadcasts SET status='cancelled'
           WHERE id=$1 AND created_by=$2 RETURNING id""", sid, uid)
'''


# Запрос, собранный из кусков через `+`: так пишет `retry_operation`, когда
# вставляет в середину условие из `operation_bus.REAL_TARGET_SQL`.
_SCOPED_CONCAT = '''
async def ok4(request):
    uid = _get_uid(request)
    op_id = int(request.match_info["op_id"])
    return await pool.fetchrow(
        "SELECT op_type, (SELECT COUNT(*) FROM operation_log ol "
        " WHERE ol.op_id=operation_queue.id AND ol.status='error'"
        + _obus.REAL_TARGET_SQL + ") AS err_cnt "
        "FROM operation_queue WHERE id=$1 AND owner_id=$2",
        op_id, uid)
'''

_LEAKY_CONCAT = '''
async def leaky2(request):
    uid = _get_uid(request)
    op_id = int(request.match_info["op_id"])
    return await pool.fetchrow(
        "SELECT op_type, (SELECT COUNT(*) FROM operation_log ol "
        " WHERE ol.op_id=operation_queue.id AND ol.status='error'"
        + _obus.REAL_TARGET_SQL + ") AS err_cnt "
        "FROM operation_queue WHERE id=$1",
        op_id)
'''


def test_probe_catches_a_real_leak():
    assert _unscoped(_LEAKY) == ["leaky"]


def test_a_query_glued_from_parts_is_one_query():
    """Склейка через `+` — один запрос, и скоуп в его хвосте считается.

    Измеритель, считавший каждый литерал отдельно, видел первую часть без
    `owner_id` и объявлял `retry_operation` неотскоупленным. Цена ложной
    находки в храповике безопасности выше обычной: следующий разбор заносит
    ручку в исключения, и дыра появляется там, где её не было.
    """
    assert _unscoped(_SCOPED_CONCAT) == []


def test_a_query_glued_from_parts_still_shows_a_real_leak():
    """И обратное: склейка не стала способом спрятать отсутствие скоупа."""
    assert _unscoped(_LEAKY_CONCAT) == ["leaky2"]


def test_probe_does_not_slander_scoped_handlers():
    """Три формы записи, все встречаются в файле: тройные кавычки, одинарные и
    колонка владения с другим именем."""
    for src in (_SCOPED_DOUBLE, _SCOPED_SINGLE, _SCOPED_CREATED_BY):
        assert _unscoped(src) == [], src.strip().splitlines()[1]


def test_probe_ignores_handlers_that_take_no_id_from_the_path():
    """Выборка по одному uid безопасна и под проверку попадать не должна."""
    src = '''
async def mine(request):
    uid = _get_uid(request)
    return await pool.fetch("SELECT id FROM tg_accounts WHERE owner_id=$1", uid)
'''
    assert list(_handlers_with_path_param(src)) == []


# ── Сторожа признанных проверок доступа ───────────────────────────────────────

_GATED = """
async def gated(request):
    uid = _get_uid(request)
    bot_id = int(request.match_info["bot_id"])
    if not await _user_can_use_bot(pool, uid, bot_id):
        return _err("Бот не найден", 404)
    return await pool.fetch("SELECT id FROM auto_replies WHERE bot_id=$1", bot_id)
"""


def test_a_recognised_access_gate_counts_as_scope():
    assert _unscoped(_GATED) == [], (
        "проверка доступа не признана — пришлось бы копировать условие владения "
        "в каждый запрос, а это те самые четыре копии, которые уже разъезжались")


def test_an_unknown_gate_does_not_count():
    """Иначе достаточно было бы завести функцию с похожим именем."""
    fake = _GATED.replace("_user_can_use_bot", "_looks_like_a_check")
    assert _unscoped(fake) == ["gated"]


def test_every_recognised_gate_exists_and_is_fail_closed():
    """Проверка из списка обязана существовать и закрываться при сбое базы.

    `_safe_count` отдаёт 0 при ошибке, то есть доступ закрывается. Проверка,
    которая при сбое пускает, сделала бы запись в списке разрешением на дыру.
    """
    # Помощники _safe_* ловят ошибку базы и отдают 0 / None — хендлер по такому
    # ответу ОТКАЗЫВАЕТ. Это и есть fail-closed.
    _FAIL_CLOSED = ("_safe_count(", "_safe_fetchval(", "_safe_fetchrow(")
    for gate in _ACCESS_GATES:
        if any(f"async def {gate}(" in src for src in _SOURCES):
            # Границы функции — по разбору: срез фиксированной длины рвёт
            # длинную проверку и молча выключает утверждение ниже.
            body = _any_gate_source(gate)
            assert body, f"{gate} в списке, но в коде нет"
            assert any(h in body for h in _FAIL_CLOSED), (
                f"{gate} не пользуется fail-closed помощником — при ошибке базы она "
                f"может ОТКРЫТЬ доступ, и признавать её нельзя")
            continue
        # Проверка из database/db.py (get_workspace_role): она ошибку базы НЕ
        # глотает, а бросает. Это тоже закрывает доступ, но только пока каждый
        # её вызов стоит внутри try — иначе исключение улетит наверх уже за
        # пределами хендлера. Поэтому проверяем оба условия.
        body = _gate_source(gate, _DB_SRC)
        assert body, f"{gate} в списке, но в коде нет"
        assert "except" not in body, (
            f"{gate} глотает ошибку базы — при сбое может ОТКРЫТЬ доступ")
        unguarded = set()
        for src in _SOURCES:
            unguarded |= _calls_outside_try(gate, src)
        assert not unguarded, (
            f"{gate} вызывается вне try в: {sorted(unguarded)} — при сбое базы "
            f"ответ не превратится в отказ")


# ── Вторая половина класса: значение из ТЕЛА запроса ───────────────────────

# Любое значение, прочитанное из разобранного тела. Намеренно не только ключи с
# `id` в имени: `WHERE phone=$1` без владельца — тот же чужой доступ.
_BODY_VALUE = re.compile(r"""(?:data|body|payload)\.get\(\s*['"]([a-z0-9_]+)['"]""",
                         re.I)

_PROBE_STEAL_BY_ID = """
async def steal_a_channel(request):
    data = await request.json()
    cid = int(data.get("channel_id"))
    row = await pool.fetchrow(
        "SELECT title FROM managed_channels WHERE channel_id=$1", cid)
    return _json_resp({"title": row["title"]})
"""

_PROBE_SCOPED_BY_ID = """
async def read_my_channel(request):
    data = await request.json()
    cid = int(data.get("channel_id"))
    row = await pool.fetchrow(
        "SELECT title FROM managed_channels WHERE channel_id=$1 AND owner_id=$2",
        cid, uid)
    return _json_resp({"title": row["title"]})
"""

_PROBE_VIA_GATE = """
async def bot_setting_via_gate(request):
    data = await request.json()
    bot_id = int(data.get("bot_id"))
    if not await _user_can_use_bot(pool, uid, bot_id):
        return _err("Бот не найден", 404)
    await pool.execute("UPDATE managed_bots SET greeting=$1 WHERE bot_id=$2",
                       data.get("greeting"), bot_id)
    return _json_resp({"ok": True})
"""

# Ключ без «id» в имени: узкий отбор по именам ключей пропустил бы ровно это,
# а отдаётся здесь самое ценное, что есть у аккаунта.
_PROBE_STEAL_BY_PHONE = """
async def steal_by_phone(request):
    data = await request.json()
    phone = validate_string(data.get("phone"), max_len=32)
    row = await pool.fetchrow(
        "SELECT session_str FROM tg_accounts WHERE phone=$1", phone)
    return _json_resp({"session": row["session_str"]})
"""


def _body_scope_findings(extra: str | None = None) -> tuple[list[str], int]:
    """(неотскоупленные ручки, сколько всего отобрано) по телу запроса."""
    bad: list[str] = []
    total = 0
    for src in _SOURCES + ((extra,) if extra else ()):
        tree = ast.parse(src)
        consts = _sql_constants(src)
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.AsyncFunctionDef, ast.FunctionDef)):
                continue
            seg = ast.get_source_segment(src, fn) or ""
            # id из пути — забота первой половины, не этой.
            if "request.match_info" in seg or not _BODY_VALUE.search(seg):
                continue
            if not _DB_CALL.search(seg):
                continue
            sqls = _sql_literals(fn, consts)
            if not sqls:
                continue
            total += 1
            if any(_OWNER.search(q) for q in sqls):
                continue
            if any(g in seg for g in _ACCESS_GATES):
                continue
            bad.append(fn.name)
    return sorted(bad), total


def test_every_body_param_handler_is_owner_scoped():
    bad, _total = _body_scope_findings()
    assert bad == [], (
        "значение из тела запроса подставляется клиентом так же свободно, как "
        "сегмент пути: запрос без колонки владения отдаёт чужие данные любому "
        "авторизованному — " + ", ".join(bad))


def test_the_body_half_still_selects_its_handlers():
    """Обмелевший отбор — вечно зелёное правило ни о чём."""
    _bad, total = _body_scope_findings()
    assert total >= 70, (
        f"отбор по телу запроса обмелел до {total} ручек — скорее всего сломан "
        "он, а не API")


def test_an_unscoped_body_id_is_caught():
    bad, _t = _body_scope_findings(_PROBE_STEAL_BY_ID)
    assert "steal_a_channel" in bad, (
        "правило не видит чужой доступ по значению из тела — оно пустое")


def test_a_scoped_body_id_is_spared():
    bad, _t = _body_scope_findings(_PROBE_SCOPED_BY_ID)
    assert "read_my_channel" not in bad, (
        "отскоупленная ручка объявлена дырой: ложная находка в храповике "
        "безопасности дороже обычной — следующий разбор заносит ручку в "
        "исключения, и дыра появляется там, где её не было")


def test_a_fail_closed_gate_counts_as_scope():
    """Скоуп, живущий внутри признанной проверки, повторять в SQL не требуется."""
    bad, _t = _body_scope_findings(_PROBE_VIA_GATE)
    assert "bot_setting_via_gate" not in bad


def test_a_key_without_id_in_its_name_is_still_checked():
    """Узкий отбор по именам ключей пропустил бы ровно этот случай."""
    bad, _t = _body_scope_findings(_PROBE_STEAL_BY_PHONE)
    assert "steal_by_phone" in bad, (
        "чужой доступ по ключу без «id» в имени не замечен — отбор назван "
        "механизмом, а не свойством")

def test_body_scope_resolves_named_cte_in_a_concatenated_query():
    code = """
_BASE = "WITH scoped AS (SELECT id, text FROM items WHERE owner_id=$1) "
async def read_by_public_key(request):
    data = await request.json()
    key = data.get("item_id")
    row = await pool.fetchrow(_BASE + "SELECT text FROM scoped WHERE id=$2", uid, key)
    return _json_resp({"text": row["text"]})
"""
    bad, total = _body_scope_findings(code)
    assert total >= 1
    assert "read_by_public_key" not in bad
    unscoped, _ = _body_scope_findings(code.replace(" WHERE owner_id=$1", ""))
    assert "read_by_public_key" in unscoped
