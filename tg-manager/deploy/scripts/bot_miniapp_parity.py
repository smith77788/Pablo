"""Карта «действие бота → маршрут и экран мини-аппа» (эпик S3).

Зачем. Владелец: «многое есть в боте, но нет в мини-аппе». Первая прикидка
по совпадению имён разделов (AUDIT_MODULES.md, раздел 4) нашла 10 разделов
без пары, но совпадение имени не значит, что действие выведено. Эта карта
сравнивает не имена, а то, ЧТО делает каждый обработчик бота: какие функции
базы и сервисов он вызывает и какие операции ставит в очередь. Действие
считается выведенным в мини-апп, если те же вызовы делает маршрут, к
которому мини-апп обращается, или мини-апп сам ставит ту же операцию.

Как считается.
  * Обработчик бота — функция с декоратором router.callback_query/message
    (и прочими router.*). Его вызовы собираются вместе с вызовами локальных
    помощников того же файла (до трёх уровней).
  * Маршрут мини-аппа — app.router.add_*(path, handler) в services/mini_app*.py;
    вызовы его обработчика собираются так же. Маршрут «используется», если
    его путь встречается в JS мини-аппа.
  * Значимые вызовы — database.db.*, services.* (кроме служебных: форматирование,
    клавиатуры, журналирование) и operation_bus.submit с литералом типа.
  * Итог по обработчику: «есть» — все значимые вызовы есть у используемых
    маршрутов; «частично» — часть; «нет» — ни одного; «меню» — значимых
    вызовов нет (навигация, справка).

Ограничения (сказано и в отчёте): вызов того же сервиса не доказывает ту же
кнопку и тот же сценарий; динамический тип операции не виден; вызовы через
getattr и строки не видны. Карта — список кандидатов на перенос, а не приговор.

Запуск: python3 deploy/scripts/bot_miniapp_parity.py [--md OUT.md] [--json OUT.json]
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

# Сервисы, которые есть почти в каждом обработчике и ничего не говорят о
# действии: тексты, клавиатуры, журнал, проверки доступа, форматирование.
SERVICE_NOISE = re.compile(
    r"^(services\.(i18n|texts?|fmt|formatting|format\w*|ui\w*|keyboards?|log\w*|metrics|"
    r"telemetry|audit_log|rate_limit\w*|plans?|plan_gate|access|permissions?|paywall|"
    r"html\w*|escape\w*|time\w*|tz\w*|humanize\w*|emoji\w*|safe\w*|errors?|error_text|"
    r"tips?|hints?|help\w*|onboarding_hints?|feature_flags?|config\w*|settings_cache)\b"
    r"|bot\.|aiogram\.|asyncpg\.|logging\.)"
)
# Учёт поверх действия, а не само действие: след перехода между разделами
# (behavioral_engine), строка журнала карточки лида, «был активен» участника,
# кэш ответа проверки регистрации, отметка о ручном восстановлении, уборка
# незавершённого входа. Мини-апп делает то же действие без этой бухгалтерии,
# и карта не должна считать её недостающей кнопкой.
BOOKKEEPING = re.compile(
    r"^services\.(behavioral_engine\.record_\w+|lead_desk\.log_action|"
    r"community_society\.touch_member|registration_checker\.cache_result|"
    r"recovery_engine\.log_manual_recovery|account_manager\.cleanup_(?:qr_)?pending)$")
DB_NOISE = re.compile(r"^db\.(get_user|ensure_user|upsert_user|touch_user|get_user_lang|"
                      r"get_lang|log_\w+|track_\w+|record_event)$")


@dataclass
class Unit:
    module: str
    name: str
    lineno: int
    trigger: str = ""
    calls: set[str] = field(default_factory=set)
    ops: set[str] = field(default_factory=set)


def _imports(tree: ast.Module) -> dict[str, str]:
    """Локальное имя → полное имя (database.db, services.x, services.x.f)."""
    out: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                out[(a.asname or a.name).split(".")[0] if not a.asname else a.asname] = a.name
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            for a in node.names:
                out[a.asname or a.name] = node.module + "." + a.name
    return out


def _norm(full: str) -> str:
    full = full.replace("database.db.", "db.")
    if full.startswith("database.") and full.count(".") == 1:
        full = "db." + full.split(".", 1)[1]
    return full


def _dotted(node: ast.AST) -> str | None:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def _resolve(dotted: str, imp: dict[str, str]) -> str | None:
    head, _, rest = dotted.partition(".")
    if head not in imp:
        return None
    full = imp[head] + ("." + rest if rest else "")
    full = _norm(full)
    if full.startswith(("db.", "services.", "database.")):
        return full
    return None


def _significant(c: str) -> bool:
    if c.startswith("sql."):
        return True
    # GEO_PRESETS.get(), ROLE_LIBRARY.items() — чтение справочника-константы,
    # а не действие.
    if any(re.fullmatch(r"_?[A-Z][A-Z0-9_]+", part) for part in c.split(".")):
        return False
    if c.startswith("db."):
        return not DB_NOISE.match(c)
    if c.startswith("database."):
        return c.count(".") >= 2
    if c.startswith("services."):
        if SERVICE_NOISE.match(c) or BOOKKEEPING.match(c):
            return False
        # services.x без функции — обращение к модулю, а не вызов
        return c.count(".") >= 2
    return False


SQL_WRITE = re.compile(r"\b(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM)\s+([a-z_][a-z0-9_]*)", re.IGNORECASE)
SQL_READ = re.compile(r"\b(?:FROM|JOIN)\s+([a-z_][a-z0-9_]*)", re.IGNORECASE)
SQL_HINT = re.compile(r"\b(SELECT|INSERT|UPDATE|DELETE)\b")
# Таблицы, которые читают почти все экраны ради владельца и языка.
SQL_NOISE = {"users", "user_settings", "bot_users_lang", "unnest", "jsonb_array_elements",
             "jsonb_each", "generate_series", "lateral", "only", "pg_stat_activity", "information_schema"}


_TABLES: set[str] | None = None


def _known_tables() -> set[str]:
    """Таблицы из CREATE TABLE в коде и миграциях: отсекает EXTRACT(x FROM col),
    DO UPDATE SET и прочие слова после FROM/UPDATE, которые не таблицы."""
    global _TABLES
    if _TABLES is None:
        rx = re.compile(r"CREATE\s+(?:UNLOGGED\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([a-z_][a-z0-9_]*)", re.IGNORECASE)
        found: set[str] = set()
        for dp, dns, fns in os.walk(ROOT):
            dns[:] = [d for d in dns if d not in (".git", "node_modules", "mini_app", "tests")]
            for fn in fns:
                if fn.endswith((".sql", ".py")):
                    try:
                        with open(os.path.join(dp, fn), encoding="utf-8", errors="replace") as f:
                            found |= {m.lower() for m in rx.findall(f.read())}
                    except OSError:
                        pass
        _TABLES = found
    return _TABLES


UPD_SET = re.compile(r"\bUPDATE\s+([a-z_][a-z0-9_]*)\s+(?:AS\s+\w+\s+|\w+\s+)?SET\s+(.*?)(?:\bWHERE\b|\bFROM\b|\bRETURNING\b|$)", re.IGNORECASE | re.DOTALL)
INS_COLS = re.compile(r"\bINSERT\s+INTO\s+([a-z_][a-z0-9_]*)\s*\(([^)]*)\)", re.IGNORECASE)
DEL = re.compile(r"\bDELETE\s+FROM\s+([a-z_][a-z0-9_]*)", re.IGNORECASE)


def _set_cols(clause: str) -> set[str]:
    cols, depth, cur = set(), 0, ""
    for ch in clause:
        depth += ch == "("
        depth -= ch == ")"
        if ch == "," and depth == 0:
            cols.add(cur); cur = ""
        else:
            cur += ch
    cols.add(cur)
    out = set()
    for c in cols:
        m = re.match(r"\s*([a-z_][a-z0-9_]*)\s*=", c, re.IGNORECASE)
        if m:
            out.add(m.group(1).lower())
    return out


def sql_effects(text: str) -> set[str]:
    """Эффекты одной SQL-строки.
    sql.write.T.col — UPDATE T SET col; sql.insert.T — INSERT INTO T;
    sql.delete.T — DELETE FROM T; sql.read.T — чтение T. Служебные колонки
    (updated_at и подобные) отбрасываются: по ним не отличить действие."""
    if not SQL_HINT.search(text):
        return set()
    known = _known_tables()
    out: set[str] = set()
    for t, clause in UPD_SET.findall(text):
        t = t.lower()
        if t in known and t not in SQL_NOISE:
            cols = _set_cols(clause) - {"updated_at", "last_updated", "modified_at", "version"}
            out |= {f"sql.write.{t}.{c}" for c in cols} or {f"sql.write.{t}"}
    for t, _cols in INS_COLS.findall(text):
        if t.lower() in known and t.lower() not in SQL_NOISE:
            out.add("sql.insert." + t.lower())
    for t in DEL.findall(text):
        if t.lower() in known and t.lower() not in SQL_NOISE:
            out.add("sql.delete." + t.lower())
    if re.search(r"\bSELECT\b", text, re.IGNORECASE):
        written = {e.split(".")[2] for e in out}
        out |= {"sql.read." + x for x in ({m.lower() for m in SQL_READ.findall(text)} & known)
                - SQL_NOISE - written}
    return out


def _sql_tables(fn: ast.AST) -> set[str]:
    out: set[str] = set()
    for node in ast.walk(fn):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            out |= sql_effects(node.value)
        elif isinstance(node, ast.JoinedStr):
            out |= sql_effects("".join(v.value if isinstance(v, ast.Constant) else " x "
                                       for v in node.values))
    return out


def _op_literal(call: ast.Call) -> str | None:
    f = _dotted(call.func) or ""
    if not f.endswith("submit"):
        return None
    if len(call.args) >= 3 and isinstance(call.args[2], ast.Constant) and isinstance(call.args[2].value, str):
        return call.args[2].value
    for kw in call.keywords:
        if kw.arg == "op_type" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
            return kw.value.value
    return None


_BOT_API_METHODS: dict[str, str] | None = None


def bot_api_methods() -> dict[str, str]:
    """Имя метода Bot API («setMyName») → обёртка services.bot_api.set_name.
    Мини-апп и исполнители операций часто зовут метод строкой через общий
    помощник, а бот — обёрткой; без этой таблицы карта считает это разными
    действиями."""
    global _BOT_API_METHODS
    if _BOT_API_METHODS is None:
        _BOT_API_METHODS = {}
        path = os.path.join(ROOT, "services", "bot_api.py")
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                tree = ast.parse(f.read())
            for fn in tree.body:
                if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) or fn.name.startswith("_"):
                    continue
                for node in ast.walk(fn):
                    if (isinstance(node, ast.Call) and _dotted(node.func) == "_call" and len(node.args) >= 3
                            and isinstance(node.args[2], ast.Constant) and isinstance(node.args[2].value, str)):
                        _BOT_API_METHODS.setdefault(node.args[2].value, "services.bot_api." + fn.name)
    return _BOT_API_METHODS


class ModuleIndex:
    def __init__(self, path: str):
        self.path = path
        self.module = os.path.relpath(path, ROOT)[:-3].replace(os.sep, ".")
        with open(path, encoding="utf-8") as f:
            self.tree = ast.parse(f.read(), filename=path)
        self.imp = _imports(self.tree)
        self.funcs: dict[str, ast.AST] = {}
        # Обработчики мини-аппа объявлены внутри setup_routes (замыкание над
        # pool), поэтому индексируем функции любого уровня; верхний уровень
        # выигрывает у вложенной функции с тем же именем.
        for node in ast.walk(self.tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.funcs.setdefault(node.name, node)
        for node in self.tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.funcs[node.name] = node
        self._cache: dict[str, tuple[set[str], set[str]]] = {}
        # SQL, вынесенный в константу модуля (_LIST_SQL = """SELECT …""").
        self.sql_consts: dict[str, set[str]] = {}
        for node in self.tree.body:
            if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                effs = _sql_tables(node.value)
                if effs:
                    for t in targets:
                        if isinstance(t, ast.Name):
                            self.sql_consts[t.id] = effs

    def direct(self, fn: ast.AST) -> tuple[set[str], set[str], set[str]]:
        calls, ops, local = set(), set(), set()
        for node in ast.walk(fn):
            # Функцию передают и значением: door = _aba.add_role if … else …
            if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
                d = _dotted(node)
                r = _resolve(d, self.imp) if d else None
                if r and r.count(".") >= (1 if r.startswith("db.") else 2) \
                        and r.rpartition(".")[2][:1].islower():
                    calls.add(r)
            if not isinstance(node, ast.Call):
                continue
            d = _dotted(node.func)
            if d:
                r = _resolve(d, self.imp)
                if r:
                    calls.add(r)
                elif "." not in d and d in self.funcs:
                    local.add(d)
            op = _op_literal(node)
            if op:
                ops.add(op)
        if self.module != "services.bot_api":
            methods = bot_api_methods()
            for node in ast.walk(fn):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in methods:
                    calls.add(methods[node.value])
        calls |= _sql_tables(fn)
        if self.sql_consts:
            for node in ast.walk(fn):
                if isinstance(node, ast.Name) and node.id in self.sql_consts:
                    calls |= self.sql_consts[node.id]
        return calls, ops, local

    def closure(self, name: str, depth: int = 3) -> tuple[set[str], set[str]]:
        key = f"{name}:{depth}"
        if key in self._cache:
            return self._cache[key]
        self._cache[key] = (set(), set())  # от рекурсии
        fn = self.funcs.get(name)
        if fn is None:
            return set(), set()
        calls, ops, local = self.direct(fn)
        if depth > 0:
            for l in local:
                if l == name:
                    continue
                c2, o2 = self.closure(l, depth - 1)
                calls |= c2
                ops |= o2
        self._cache[key] = (calls, ops)
        return calls, ops


def _trigger(dec: ast.Call, src: str) -> str:
    seg = ast.get_source_segment(src, dec) or ""
    seg = re.sub(r"\s+", " ", seg)
    return seg[:140]


def bot_units() -> list[Unit]:
    units = []
    hdir = os.path.join(ROOT, "bot", "handlers")
    for fn in sorted(os.listdir(hdir)):
        if not fn.endswith(".py") or fn == "__init__.py":
            continue
        path = os.path.join(hdir, fn)
        idx = ModuleIndex(path)
        with open(path, encoding="utf-8") as f:
            src = f.read()
        for name, node in idx.funcs.items():
            trig = ""
            for dec in node.decorator_list:
                if isinstance(dec, ast.Call):
                    d = _dotted(dec.func) or ""
                    if d.startswith("router.") or d.endswith(("_router.callback_query", "_router.message")):
                        trig = _trigger(dec, src)
                        break
            if not trig:
                continue
            calls, ops = idx.closure(name)
            units.append(Unit(fn[:-3], name, node.lineno, trig,
                              {c for c in calls if _significant(c)}, ops))
    return units


ROUTE_RE = re.compile(r"add_(get|post|put|delete|patch|route)$")


def miniapp_routes() -> list[Unit]:
    sdir = os.path.join(ROOT, "services")
    mods: dict[str, ModuleIndex] = {}
    for fn in os.listdir(sdir):
        if fn.startswith("mini_app") and fn.endswith(".py"):
            mods["services." + fn[:-3]] = ModuleIndex(os.path.join(sdir, fn))
    out = []
    for idx in mods.values():
        for node in ast.walk(idx.tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and ROUTE_RE.search(node.func.attr)):
                continue
            args = node.args
            if node.func.attr == "add_route":
                args = args[1:]
            if len(args) < 2 or not isinstance(args[0], ast.Constant):
                continue
            path, h = args[0].value, args[1]
            target_mod, target_fn = idx, None
            d = _dotted(h)
            if isinstance(h, ast.Lambda):
                continue
            if d and "." not in d:
                if d in idx.funcs:
                    target_fn = d
                elif d in idx.imp and idx.imp[d].rsplit(".", 1)[0] in mods:
                    target_mod = mods[idx.imp[d].rsplit(".", 1)[0]]
                    target_fn = idx.imp[d].rsplit(".", 1)[1]
            elif d:
                head, _, attr = d.partition(".")
                full = idx.imp.get(head)
                if full in mods:
                    target_mod, target_fn = mods[full], attr
            if not target_fn:
                continue
            calls, ops = target_mod.closure(target_fn)
            out.append(Unit(target_mod.module, target_fn, 0, f"{node.func.attr[4:].upper()} {path}",
                            {c for c in calls if _significant(c)}, ops))
    return out


def miniapp_js() -> str:
    parts = []
    mdir = os.path.join(ROOT, "mini_app")
    for dp, _, fns in os.walk(mdir):
        if "vendor" in dp:
            continue
        for fn in fns:
            if fn.endswith((".js", ".html")):
                with open(os.path.join(dp, fn), encoding="utf-8", errors="replace") as f:
                    parts.append(f.read())
    return "\n".join(parts)


def route_used(path: str, js: str) -> bool:
    if not path.startswith("/api/miniapp/"):
        return False
    static = re.split(r"\{[^}]+\}", path)
    first = static[0]
    if first.rstrip("/") == "/api/miniapp":
        return False
    # '/api/miniapp/x/' + id: статическая часть до параметра часто
    # собирается в JS без завершающей косой черты.
    tail = first[len("/api/miniapp"):].rstrip("/")
    if tail not in js:
        return False
    if len(static) > 1:
        rest = [s for s in static[1:] if s.strip("/")]
        return all(s.rstrip("/") in js for s in rest)
    return True


class EffectIndex:
    """SQL-эффекты функций database/*.py и services/*.py по полному имени
    (db.f, services.mod.f). Бот и мини-апп часто делают одно и то же разными
    функциями (db.update_account_tags против прямого UPDATE в маршруте), и
    сравнивать надо то, что меняется в базе, а не имя функции."""

    def __init__(self):
        self.mods: dict[str, ModuleIndex] = {}
        for sub in ("database", "database/repos", "services", "services/op_drivers"):
            d = os.path.join(ROOT, sub)
            if not os.path.isdir(d):
                continue
            for fn in os.listdir(d):
                if fn.endswith(".py"):
                    key = "db" if (sub, fn) == ("database", "db.py") else f"{sub.replace('/', '.')}.{fn[:-3]}"
                    try:
                        self.mods[key] = ModuleIndex(os.path.join(d, fn))
                    except SyntaxError:
                        pass
        self._cache: dict[str, set[str]] = {}

    def is_pure(self, qual: str) -> bool:
        """Синхронная функция без SQL: форматирование, проверка, вычисление.
        Действием она не является, сравнивать её не нужно."""
        mod, _, fn = qual.rpartition(".")
        idx = self.mods.get(mod)
        node = idx.funcs.get(fn) if idx else None
        return isinstance(node, ast.FunctionDef) and not self.effects(qual)

    def is_getter(self, qual: str) -> bool:
        """Чтение без своего SQL (через общий помощник): get_/count_/list_."""
        fn = qual.rpartition(".")[2]
        return bool(re.match(r"_?(get|count|list|fetch_owned|is|has|load|find)_", fn)) and \
            not _changes(self.effects(qual))

    def effects(self, qual: str) -> set[str]:
        return {c for c in self.reach(qual) if c.startswith("sql.")}

    def reach(self, qual: str, depth: int = 3) -> set[str]:
        """Всё, до чего доходит функция: её SQL-эффекты и имена вызванных
        функций базы и сервисов, через модули, на depth уровней."""
        key = f"{qual}:{depth}"
        if key in self._cache:
            return self._cache[key]
        self._cache[key] = set()
        mod, _, fn = qual.rpartition(".")
        idx = self.mods.get(mod)
        out: set[str] = set()
        if idx and fn not in idx.funcs and fn in idx.imp:
            # db.py перевыставляет функции из database/repos/*: идём к источнику.
            target = _norm(idx.imp[fn])
            if target != qual:
                out = self.reach(target, depth)
        elif idx and fn in idx.funcs:
            calls, _ops = idx.closure(fn, 2)
            out = set(calls)
            if depth > 0:
                for c in calls:
                    if not c.startswith("sql.") and c != qual:
                        out |= self.reach(c, depth - 1)
        self._cache[key] = out
        return out


def op_executors(eff: EffectIndex) -> dict[str, tuple[str, str]]:
    """Тип операции → (модуль, функция исполнителя) по таблице разбора в
    services/op_worker.py: словари вида {"read_all_dialogs": _exec_read_all_dialogs}."""
    idx = eff.mods.get("services.op_worker")
    out: dict[str, tuple[str, str]] = {}
    if not idx:
        return out
    for node in ast.walk(idx.tree):
        if not isinstance(node, ast.Dict) or len(node.keys) < 20:
            continue
        for k, v in zip(node.keys, node.values):
            if not (isinstance(k, ast.Constant) and isinstance(k.value, str) and isinstance(v, ast.Name)):
                continue
            name = v.id
            if name in idx.funcs:
                out[k.value] = ("services.op_worker", name)
            elif name in idx.imp:
                full = _norm(idx.imp[name])
                out[k.value] = (full.rpartition(".")[0], full.rpartition(".")[2])
    return out


def _changes(effs: set[str]) -> set[str]:
    return {e for e in effs if not e.startswith("sql.read.")}


def build() -> dict:
    js = miniapp_js()
    routes = miniapp_routes()
    used = [r for r in routes if route_used(r.trigger.split(" ", 1)[1], js)]
    eff = EffectIndex()
    covered_calls: dict[str, list[str]] = defaultdict(list)
    covered_effects: set[str] = set()
    for r in used:
        for c in r.calls:
            covered_calls[c].append(r.trigger)
            if c.startswith("sql."):
                covered_effects.add(c)
            else:
                # Дальше прямого вызова засчитываем только хранение (SQL и
                # функции базы): сервис, который маршрут дёргает изнутри ради
                # проверки, ещё не значит, что его действие выведено на экран.
                # Сервис засчитывается своими SQL и функциями базы, но не
                # сервисами, которые он сам вызывает (их действие на экран
                # маршрута не выведено). Функция базы — со всеми её помощниками.
                # Маршрут часто зовёт фасад мини-аппа (sales_autopilot.create_agent →
                # agent_address.create_address): сервисы на шаг глубже тоже
                # засчитываем, а дальше — нет.
                direct = set(eff.reach(c, 0))
                for x in list(direct):
                    if x.startswith("services."):
                        direct |= {y for y in eff.reach(x, 0) if y.startswith(("services.", "sql."))}
                stores = {x for x in direct if x.startswith(("db.", "database."))}
                if c.startswith(("db.", "database.")):
                    stores.add(c)
                for x in direct | {y for st in stores for y in eff.reach(st)}:
                    if x.startswith("sql."):
                        covered_effects.add(x)
                    else:
                        covered_calls[x].append(r.trigger)
    # Запись в таблицу означает, что экран её и показывает.
    covered_effects |= {"sql.read." + e.split(".")[2] for e in covered_effects if not e.startswith("sql.read.")}

    def coverage(c: str) -> tuple[int, set[str]]:
        """2 — выведено, 1 — выведено с отличием (чего нет), 0 — нет."""
        if c in covered_calls:
            return 2, set()
        if c.startswith("sql."):
            return (2, set()) if c in covered_effects else (0, {c})
        e = eff.effects(c)
        if not e and eff.is_getter(c):
            return 2, set()
        ch = _changes(e) or e
        if not ch:
            return 0, set()
        lack = ch - covered_effects
        if not lack:
            return 2, set()
        return (1 if lack != ch else 0), lack

    covered_ops = {o for r in used for o in r.ops}
    covered_ops |= set(re.findall(r"""op_type['"]?\s*[:=]\s*['"]([a-z0-9_]+)['"]""", js))
    covered_ops |= set(re.findall(r"""['"]/api/miniapp/(?:ops|operations)/([a-z0-9_]+)['"]""", js))
    # Маршрут часто выбирает тип операции из словаря или условием
    # (op_type = "bulk_leave" if … else …), и литерала в вызове submit нет.
    # Тип операции, который строкой стоит в коде маршрутов мини-аппа, считаем
    # поставленным оттуда.
    executors = op_executors(eff)
    api_text = "\n".join(open(os.path.join(ROOT, "services", f), encoding="utf-8").read()
                         for f in os.listdir(os.path.join(ROOT, "services"))
                         if f.startswith("mini_app") and f.endswith(".py"))
    covered_ops |= {op for op in executors if re.search(r"""['"]%s['"]""" % re.escape(op), api_text)}

    # Бот часто делает действие прямо из обработчика (account_manager.post_to_
    # channel), а мини-апп ставит операцию, исполнитель которой делает то же
    # самое. Операция, которую мини-апп ставит, засчитывает всё, до чего
    # доходит её исполнитель (сервисы — на шаг глубже, база — целиком).
    for op, (mod, fn) in executors.items():
        if op not in covered_ops:
            continue
        reach = set(eff.reach(f"{mod}.{fn}", 1))
        stores = {x for x in reach if x.startswith(("db.", "database."))}
        for x in reach | {y for st in stores for y in eff.reach(st)}:
            if x.startswith("sql."):
                covered_effects.add(x)
            else:
                covered_calls[x].append("операция " + op)

    rows = []
    for u in bot_units():
        sig = sorted(c for c in u.calls if c.startswith("sql.") or not eff.is_pure(c))
        cov = {c: coverage(c) for c in sig}
        have = [c for c in sig if cov[c][0] == 2]
        partly = [c for c in sig if cov[c][0] == 1]
        miss = [c for c in sig if cov[c][0] == 0]
        ops_have = sorted(o for o in u.ops if o in covered_ops)
        ops_miss = sorted(o for o in u.ops if o not in covered_ops)
        total = len(sig) + len(u.ops)
        got = len(have) + len(ops_have)
        if total == 0:
            status = "меню"
        elif got == total:
            status = "есть"
        elif got == 0 and not partly:
            status = "нет"
        else:
            status = "частично"
        miss = miss + [f"{c} (без: {', '.join(sorted(cov[c][1]))})" for c in partly]
        via = sorted({t for c in have for t in covered_calls.get(c, [])})[:3]
        rows.append({"module": u.module, "handler": u.name, "line": u.lineno,
                     "trigger": u.trigger, "status": status,
                     "missing_calls": miss, "missing_ops": ops_miss,
                     "covered_calls": have, "covered_ops": ops_have, "via": via})
    return {"routes": len(routes), "routes_used": len(used), "rows": rows}


def to_md(data: dict) -> str:
    rows = data["rows"]
    by_mod: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_mod[r["module"]].append(r)
    tot = defaultdict(int)
    for r in rows:
        tot[r["status"]] += 1
    L = []
    L.append("# Карта «действие бота → мини-апп» (эпик S3)\n")
    L.append("Строится скриптом `deploy/scripts/bot_miniapp_parity.py` по коду ветки прода. "
             "Обработчик бота считается выведенным в мини-апп, если те же вызовы базы и сервисов "
             "делает маршрут, к которому обращается мини-апп, или мини-апп ставит ту же операцию. "
             "Совпадение вызовов не доказывает ту же кнопку и тот же сценарий, поэтому «нет» и "
             "«частично» — список кандидатов на перенос, который проверяется по коду перед работой.\n")
    L.append(f"Маршрутов мини-аппа: {data['routes']}, из них вызываются из JS: {data['routes_used']}. "
             f"Обработчиков бота: {len(rows)}.\n")
    L.append("| Итог | Обработчиков |\n|---|---|")
    for k in ("есть", "частично", "нет", "меню"):
        L.append(f"| {k} | {tot[k]} |")
    L.append("")
    L.append("## Разделы бота по доле невыведенного\n")
    L.append("| Раздел | есть | частично | нет | меню |\n|---|---|---|---|---|")
    order = sorted(by_mod, key=lambda m: (-sum(r["status"] == "нет" for r in by_mod[m]),
                                          -sum(r["status"] == "частично" for r in by_mod[m]), m))
    for m in order:
        c = defaultdict(int)
        for r in by_mod[m]:
            c[r["status"]] += 1
        L.append(f"| {m} | {c['есть']} | {c['частично']} | {c['нет']} | {c['меню']} |")
    L.append("")
    L.append("## Невыведенные и частично выведенные действия\n")
    for m in order:
        bad = [r for r in by_mod[m] if r["status"] in ("нет", "частично")]
        if not bad:
            continue
        L.append(f"### {m}\n")
        for r in bad:
            miss = ", ".join(r["missing_calls"] + [f"операция {o}" for o in r["missing_ops"]])
            L.append(f"- **{r['handler']}** ({r['status']}, строка {r['line']}): нет в мини-аппе: {miss}")
        L.append("")
    return "\n".join(L) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--md")
    ap.add_argument("--json")
    a = ap.parse_args()
    data = build()
    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
    if a.md:
        with open(a.md, "w", encoding="utf-8") as f:
            f.write(to_md(data))
    tot = defaultdict(int)
    for r in data["rows"]:
        tot[r["status"]] += 1
    print(json.dumps({"routes": data["routes"], "routes_used": data["routes_used"],
                      "handlers": len(data["rows"]), **tot}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
