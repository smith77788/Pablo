#!/usr/bin/env python3
"""Компас замысла: у какой массовой операции рвётся полный путь из пункта 8.

Замысел (docs/INTENT.md, пункт 8): функция не готова без места в продукте,
рабочего ввода, предпросмотра, подтверждения, исполнения, успеха, сбоя,
повтора, отчёта и истории. Пункт 3: главный интерфейс — мини-апп.

Этот скрипт читает код (не запускает его) и для каждой операции из
operation_bus.OP_REGISTRY проверяет звенья пути:

  door      — из мини-аппа есть вызов маршрута, который ставит эту операцию;
  bot       — операцию ставит бот (второй вход, не главный);
  preview   — рядом с вызовом в мини-аппе есть предпросмотр (маршрут
              preview/preflight/estimate/dry_run/audience/check/forecast/plan,
              или сам обработчик умеет dry_run/preview);
  confirm   — перед вызовом в мини-аппе стоит askConfirm/showConfirm;
  executor  — op_worker знает исполнителя;
  trace     — исполнитель пишет итог по каждой цели в operation_log: без этого
              отчёт и CSV не скажут, что удалось, что упало, что пропущено;
  retry     — повтор не задевает уже сделанное: только упавшие цели
              (retry_targets) или исполнитель пропускает отработанное по журналу
              (completed_targets / settled_targets / completed_steps). Иначе
              «Повторить» шлёт второе сообщение тем, кто его уже получил.

Отчёт (карточка операции, лог, CSV, PDF) и история (список операций) общие
для всех операций шины, поэтому по операциям не проверяются.

Это не живой прогон: связи найдены по коду, по именам функций и маршрутов.
Каждое «нет» — повод открыть код, а не готовый приговор.

Запуск:  python deploy/scripts/intent_compass.py [--json OUT] [--md OUT]
"""
from __future__ import annotations

import argparse
import ast
import collections
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]

# Не строим и не углубляем: давление на чужие ресурсы, накрутка, обход защиты,
# поиск людей. Компас их не меряет, чтобы «разрыв» не читался как задача.
EXCLUDED = re.compile(r"^(strike|mass_report|boost_|auto_register|reg_check|osint_search)")

STEPS = ("door", "preview", "confirm", "executor", "trace", "retry")
STEP_RU = {
    "door": "вход в мини-аппе",
    "preview": "предпросмотр",
    "confirm": "подтверждение",
    "executor": "исполнитель",
    "trace": "итог по каждой цели",
    "retry": "повтор без дублей сделанного",
}
PREVIEW_ROUTE = re.compile(
    r"preview|preflight|estimate|dry|audience|forecast|/plan\b|/check\b|rights_check|"
    r"options|quote|simulate|predraft|mass_targets|preview=1", re.I)
SUBMIT_LIKE = re.compile(r"submit|kick|enqueue|launch|_queue_op|start_op|run_op|_put_op", re.I)
CONFIRM_JS = re.compile(r"\b(askConfirm|showConfirm|factoryConfirm|confirmLaunch|showPopup|launchWithPreview|"
                        r"confirmFactoryWrite|confirmDelete)\s*\(|_factoryGuard\b")


# ── реестр операций ──────────────────────────────────────────────────────────

def op_registry(root: pathlib.Path = ROOT) -> dict[str, dict]:
    tree = ast.parse((root / "services/operation_bus.py").read_text(encoding="utf-8"))
    for node in tree.body:
        target = node.target if isinstance(node, ast.AnnAssign) else (
            node.targets[0] if isinstance(node, ast.Assign) else None)
        if isinstance(target, ast.Name) and target.id == "OP_REGISTRY":
            out = {}
            for k, v in zip(node.value.keys, node.value.values):
                if not isinstance(k, ast.Constant) or not isinstance(v, ast.Dict):
                    continue
                keys = {kk.value for kk in v.keys if isinstance(kk, ast.Constant)}
                desc = ""
                for kk, vv in zip(v.keys, v.values):
                    if isinstance(kk, ast.Constant) and kk.value == "description" \
                            and isinstance(vv, ast.Constant):
                        desc = vv.value
                out[k.value] = {"keys": keys, "description": desc}
            return out
    raise SystemExit("OP_REGISTRY не найден")


# ── python: функции, вызовы, маршруты, постановки ────────────────────────────

def _modname(root: pathlib.Path, path: pathlib.Path) -> str:
    return ".".join(path.relative_to(root).with_suffix("").parts)


class _Py(ast.NodeVisitor):
    """Один модуль: функции под именем «модуль:функция», их вызовы, маршруты,
    постановки операций. Вызов связывается с функцией, только если понятно,
    какая это функция: своя функция модуля, импортированная по имени или
    вызванная через импортированный модуль. `conn.execute`, `bot.start` —
    методы объектов: по одному имени они слились бы с чужими «execute» и
    «start» и связали бы всё со всем."""

    def __init__(self, path, src, ops, mod, known_modules):
        self.path, self.src, self.stack, self.ops = path, src, [], ops
        self.mod, self.known = mod, known_modules
        self.lines = src.splitlines()
        self.local: set[str] = set()
        self.imports: dict[str, tuple] = {}
        self.dynamic: set[str] = set()      # функции, что ставят операцию по переменной
        self.fn_ops = collections.defaultdict(set)    # константы-операции внутри функции
        self.fn_names = collections.defaultdict(set)  # имена, на которые функция ссылается
        self.tables = collections.defaultdict(set)    # таблицы «ключ → операция»
        self.assign_target = None
        self.names_to_op: dict[str, str] = {}
        self.funcs: dict[str, dict] = {}
        self.raw_calls = collections.defaultdict(list)   # функция → [(вид, имя, модуль-псевдоним)]
        self.routes: list[tuple[str, str]] = []
        self.submits: list[tuple[str, str]] = []

    # первый проход: что определено и что импортировано
    def prepare(self, tree):
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.local.add(node.name)
            elif isinstance(node, ast.Import):
                for a in node.names:
                    if a.asname:
                        self.imports[a.asname] = ("mod", a.name)
                    else:
                        self.imports[a.name.split(".")[0]] = ("mod", a.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                for a in node.names:
                    full = f"{node.module}.{a.name}"
                    self.imports[a.asname or a.name] = (
                        ("mod", full) if full in self.known else ("name", node.module, a.name))

    def key(self, name: str) -> str:
        return f"{self.mod}:{name}"

    def _fn(self, node):
        k = self.key(node.name)
        rec = self.funcs.setdefault(k, {"src": "", "args": set()})
        rec["src"] += "\n".join(self.lines[node.lineno - 1:node.end_lineno])
        rec["args"] |= {a.arg for a in node.args.args + node.args.kwonlyargs}
        self.stack.append(node.name)
        self.generic_visit(node)
        self.stack.pop()

    visit_FunctionDef = visit_AsyncFunctionDef = _fn

    def resolve(self, f) -> str | None:
        if isinstance(f, ast.Name):
            if f.id in self.local:
                return self.key(f.id)
            imp = self.imports.get(f.id)
            if imp and imp[0] == "name":
                return f"{imp[1]}:{imp[2]}"
        elif isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name):
            imp = self.imports.get(f.value.id)
            if imp and imp[0] == "mod":
                return f"{imp[1]}:{f.attr}"
        return None

    def visit_Call(self, node):
        f = node.func
        name = f.attr if isinstance(f, ast.Attribute) else (f.id if isinstance(f, ast.Name) else None)
        target = self.resolve(f)
        if target and self.stack:
            self.raw_calls[self.key(self.stack[-1])].append(target)
        if name in ("add_get", "add_post", "add_put", "add_patch", "add_delete", "add_route"):
            consts = [a for a in node.args if isinstance(a, ast.Constant) and isinstance(a.value, str)]
            paths = [a.value for a in consts if a.value.startswith("/")]
            handler = node.args[-1] if node.args else None
            hkey = self.resolve(handler) if handler is not None else None
            if hkey is None and isinstance(handler, ast.Name):
                hkey = self.key(handler.id)
            if paths and hkey:
                self.routes.append((paths[0], hkey))
        if name and SUBMIT_LIKE.search(name) and self.stack:
            consts = [a.value for a in list(node.args[:4]) + [k.value for k in node.keywords
                      if k.arg in ("op_type", "op")]
                      if isinstance(a, ast.Constant) and a.value in self.ops]
            consts += [self.names_to_op[a.id] for a in node.args[:4]
                       if isinstance(a, ast.Name) and a.id in self.names_to_op]
            for a in node.args[:4]:   # f"global_presence_{kind}" — все типы с этим началом
                if isinstance(a, ast.JoinedStr) and a.values and isinstance(a.values[0], ast.Constant):
                    head = str(a.values[0].value)
                    consts += sorted(o for o in self.ops if head and o.startswith(head))
            for op in dict.fromkeys(consts):
                self.submits.append((self.key(self.stack[-1]), op))
            if not consts and (name in ("submit", "_submit") or any(
                    isinstance(a, ast.Name) and "op" in a.id for a in node.args[:4])):
                self.dynamic.add(self.stack[-1])
        self.generic_visit(node)

    def visit_Constant(self, node):
        if isinstance(node.value, str) and node.value in self.ops:
            if self.assign_target:   # таблица «ключ → операция», в модуле или в функции
                self.tables[self.assign_target].add(node.value)
            elif self.stack:
                self.fn_ops[self.stack[-1]].add(node.value)

    def visit_Name(self, node):
        if self.stack:
            self.fn_names[self.stack[-1]].add(node.id)

    def visit_Attribute(self, node):
        if self.stack:
            self.fn_names[self.stack[-1]].add(node.attr)
        self.generic_visit(node)

    def visit_Assign(self, node):
        if not self.stack and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) \
                and isinstance(node.value, ast.Constant) and node.value.value in self.ops:
            self.names_to_op[node.targets[0].id] = node.value.value   # OP_TYPE = "scheduled_fill"
        if len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) \
                and isinstance(node.value, (ast.Dict, ast.Set, ast.Tuple, ast.List)):
            self.assign_target = node.targets[0].id
            self.generic_visit(node)
            self.assign_target = None
        else:
            self.generic_visit(node)

    def visit_AnnAssign(self, node):
        if not self.stack and isinstance(node.target, ast.Name):
            self.assign_target = node.target.id
            self.generic_visit(node)
            self.assign_target = None
        else:
            self.generic_visit(node)

    def table_ops(self, fn: str) -> set[str]:
        """Операции, которые функция ставит из таблицы: свои константы и
        таблицы, на которые она ссылается."""
        out = set(self.fn_ops.get(fn, ()))
        for n in self.fn_names.get(fn, ()):
            out |= self.tables.get(n, set())
        return out


def scan_python(root: pathlib.Path = ROOT, ops: frozenset = frozenset()):
    """Граф функций продукта. Ключ функции — «модуль:имя» (services.op_worker:_exec_x)."""
    funcs: dict[str, dict] = {}
    routes: dict[str, set[str]] = collections.defaultdict(set)
    submits: dict[str, set[str]] = collections.defaultdict(set)   # op -> функции
    bot_submits: dict[str, set[str]] = collections.defaultdict(set)
    files = sorted((root / "services").rglob("*.py")) + sorted((root / "bot").rglob("*.py"))
    known = {_modname(root, p) for p in files}
    known |= {m.rsplit(".", 1)[0] for m in known if m.endswith(".__init__")}
    visitors = []
    for p in files:
        src = p.read_text(encoding="utf-8", errors="replace")
        try:
            tree = ast.parse(src)
        except SyntaxError:
            continue
        mod = _modname(root, p)
        if mod.endswith(".__init__"):
            mod = mod[: -len(".__init__")]
        v = _Py(p, src, ops, mod, known)
        v.prepare(tree)
        v.visit(tree)
        visitors.append(v)
        rel = str(p.relative_to(root))
        for k, r in v.funcs.items():
            rec = funcs.setdefault(k, {"calls": set(), "src": "", "args": set(), "files": set()})
            rec["src"] += r["src"]
            rec["args"] |= r["args"]
            rec["files"].add(rel)
        for path, h in v.routes:
            routes[h].add(path)
        if rel.endswith("operation_bus.py"):
            continue
        dest = bot_submits if rel.startswith("bot/") else submits
        for fn, op in v.submits:
            dest[op].add(fn)
        # Функция ставит тип из переменной, а значения берёт из своей таблицы
        # «кнопка → тип операции» или из таблицы модуля: ставит их все.
        for fn in v.dynamic:
            for op in v.table_ops(fn):
                dest[op].add(v.key(fn))
    # Вызов через импорт по имени из пакета (`from services.op_drivers.x import f`)
    # указывает на модуль, где f определена; повторный экспорт — на исходный.
    alias = {}
    for v in visitors:
        for name, imp in v.imports.items():
            if imp[0] == "name" and v.key(name) not in funcs:
                alias[v.key(name)] = f"{imp[1]}:{imp[2]}"

    def real(t: str) -> str:
        for _ in range(4):
            if t in funcs or t not in alias:
                return t
            t = alias[t]
        return t

    for v in visitors:
        for k, targets in v.raw_calls.items():
            funcs.setdefault(k, {"calls": set(), "src": "", "args": set(), "files": set()})
            funcs[k]["calls"] |= {real(t) for t in targets}
    scan_python.real = real
    callers: dict[str, set[str]] = collections.defaultdict(set)
    for n, r in funcs.items():
        for c in r["calls"]:
            callers[c].add(n)
    return funcs, routes, submits, bot_submits, callers


def routes_reaching(fn_names: set[str], routes, callers, depth: int = 5) -> set[str]:
    """Маршруты, чьи обработчики (сами или через вызовы) доходят до функций."""
    seen, frontier, out = set(fn_names), set(fn_names), set()
    for _ in range(depth + 1):
        for f in frontier:
            out |= routes.get(f, set())
        nxt = set()
        for f in frontier:
            nxt |= callers.get(f, set()) - seen
        seen |= nxt
        frontier = nxt
        if not frontier:
            break
    return out


def handlers_of(path: str, routes) -> set[str]:
    return {h for h, ps in routes.items() if path in ps}


_JOURNAL = {"completed_targets", "settled_targets", "completed_steps"}


def reaches_journal(fn: str, funcs, depth: int = 6) -> bool:
    """Исполнитель читает журнал уже сделанного и при повторе его не трогает."""
    seen, frontier = {fn}, {fn}
    for _ in range(depth + 1):
        for f in frontier:
            if {c.rsplit(":", 1)[-1] for c in funcs.get(f, {}).get("calls", ())} & _JOURNAL:
                return True
        nxt = set()
        for f in frontier:
            nxt |= set(funcs.get(f, {}).get("calls", ())) - seen
        seen |= nxt
        frontier = nxt & set(funcs)
        if not frontier:
            break
    return False


def reaches_log(fn: str, funcs, depth: int = 6) -> bool:
    seen, frontier = {fn}, {fn}
    for _ in range(depth + 1):
        for f in frontier:
            src = funcs.get(f, {}).get("src", "")
            if re.search(r"INSERT\s+INTO\s+operation_log", src):
                return True
        nxt = set()
        for f in frontier:
            nxt |= set(funcs.get(f, {}).get("calls", ())) - seen
        seen |= nxt
        frontier = nxt & set(funcs)
        if not frontier:
            break
    return False


def executors(root: pathlib.Path = ROOT) -> dict[str, str]:
    """Тип операции → «модуль:исполнитель» (исполнитель может жить в op_drivers)."""
    path = root / "services/op_worker.py"
    src = path.read_text(encoding="utf-8")
    v = _Py(path, src, frozenset(), "services.op_worker", set())
    v.prepare(ast.parse(src))
    out = {}
    for op, fn in re.findall(r'^\s+"([a-z_0-9]+)"\s*:\s*(_(?:exec|dispatch)_\w+)', src, re.M):
        key = v.resolve(ast.Name(id=fn)) or f"services.op_worker:{fn}"
        out[op] = scan_python.real(key) if hasattr(scan_python, "real") else key
    return out


# ── мини-апп: где вызывается маршрут и что стоит рядом ───────────────────────

def mini_app_files(root: pathlib.Path = ROOT) -> dict[str, str]:
    out = {str(p.relative_to(root)): p.read_text(encoding="utf-8", errors="replace")
           for p in sorted((root / "mini_app").rglob("*.js"))}
    html = (root / "mini_app/index.html").read_text(encoding="utf-8", errors="replace")
    out["mini_app/index.html"] = "\n".join(re.findall(r"<script[^>]*>(.*?)</script>", html, re.S))
    return out


def mini_app_js(root: pathlib.Path = ROOT) -> str:
    return "\n".join(mini_app_files(root).values())


SCREEN_SPAN = 25000   # в index.html экраны идут подряд: «тот же экран» — это окно вокруг вызова


_FN_HEAD = re.compile(r"(function\b[^{]*|=>\s*)$")
_NAME_RES = (re.compile(r"function\s+(\w+)\s*\([^)]*\)\s*$"),
             re.compile(r"(\w+)\s*[:=]\s*(?:async\s*)?(?:function\s*)?\([^)]*\)\s*(?:=>\s*)?$"),
             re.compile(r"(?:async\s+)?(\w+)\s*\([^)]*\)\s*$"))
_API = re.compile(r"/api/miniapp/[^'\"`?$\s]*")


class JsIndex:
    """Один проход по тексту: тела функций, вызовы по имени, строки маршрутов."""

    def __init__(self, text: str):
        self.text = text
        blocks, stack = [], []
        for m in re.finditer(r"[{}]", text):
            if m.group() == "{":
                stack.append(m.start())
            elif stack:
                st = stack.pop()
                head = text[max(0, st - 160):st].rstrip()
                if _FN_HEAD.search(head) or (head.endswith(")") and re.search(r"(function|async|=>)", head)):
                    name = None
                    for rx in _NAME_RES:
                        n = rx.search(head)
                        if n:
                            if n.group(1) not in ("if", "for", "while", "switch", "catch", "function"):
                                name = n.group(1)
                            break
                    blocks.append((st, m.start(), name))
        blocks.sort()
        self.blocks, self.starts = blocks, [b[0] for b in blocks]
        self.calls: dict[str, list[int]] = collections.defaultdict(list)
        for m in re.finditer(r"\b([A-Za-z_$][\w$]*)\s*\(", text):
            self.calls[m.group(1)].append(m.start())
        self.api: list[tuple[int, str]] = [(m.start(), m.group()) for m in _API.finditer(text)]

    def enclosing(self, pos: int) -> tuple[int, int, str | None]:
        import bisect
        i = bisect.bisect_left(self.starts, pos) - 1
        while i >= 0:
            st, en, name = self.blocks[i]
            if en > pos:
                return st, en, name
            i -= 1
        return max(0, pos - 1500), min(len(self.text), pos + 300), None

    def call_sites(self, path: str) -> list[int]:
        if "{" in path:
            # '/api/miniapp/niche/campaign/{cid}/presence' в коде — это
            # `/api/miniapp/niche/campaign/${id}/presence`: начало до параметра,
            # затем хвост после него, до кавычки, в той же строке вызова.
            base = path.split("{", 1)[0]
            tail = re.sub(r"\{[^}]*\}", "\x00", path.split("}", 1)[1]) if "}" in path else ""
            parts = [re.escape(x) for x in tail.split("\x00")]
            tail_rx = re.compile(r"[^\n;]{0,80}?".join(parts) + r"[?'\"`]") if tail else None
            out = []
            for p, t in self.api:
                if not t.startswith(base):
                    continue
                rest = t[len(base):]
                if tail_rx is None:
                    if not rest or rest.endswith("/") is False and "/" not in rest:
                        out.append(p)
                    continue
                if tail_rx.search(self.text, p + len(base), p + len(base) + 160) \
                        and "/" not in rest.strip("/"):
                    out.append(p)
            if not out and tail and len(tail.replace("\x00", "")) >= 8:
                # Путь собирает помощник (`_cbPath('/club/' + id + '/invite')`):
                # ищем хвост маршрута, начатый с кавычки.
                rx = re.compile(r"['\"`]" + tail_rx.pattern)
                out = [m.start() for m in rx.finditer(self.text)]
            return out
        return [p for p, t in self.api if t == path]

    def context(self, pos: int, hops: int = 2) -> str:
        """Тело функции с вызовом и тела функций, которые её вызывают (до hops)."""
        s, e, name = self.enclosing(pos)
        text, names = self.text[s:min(e, s + 20000)], {name} if name else set()
        for _ in range(hops):
            new = set()
            for n in names:
                for cp in self.calls.get(n, [])[:6]:
                    if s <= cp <= e:
                        continue
                    cs, ce, cn = self.enclosing(cp)
                    text += self.text[cs:min(ce, cs + 20000)]
                    if cn:
                        new.add(cn)
            names = new
        return text


def screen_text(indexes: dict[str, JsIndex], path: str) -> str:
    """Текст экранов, откуда зовётся маршрут: файл экрана целиком или окно в index.html."""
    out = []
    for name, ix in indexes.items():
        for pos in ix.call_sites(path)[:3]:
            if name.endswith("index.html"):
                out.append(ix.text[max(0, pos - SCREEN_SPAN):pos + SCREEN_SPAN])
            else:
                out.append(ix.text)
                break
    return "\n".join(out)


# ── сборка ───────────────────────────────────────────────────────────────────

def compass(root: pathlib.Path = ROOT) -> list[dict]:
    reg = op_registry(root)
    funcs, routes, submits, bot_submits, callers = scan_python(root, frozenset(reg))
    execs = executors(root)
    files = mini_app_files(root)
    indexes = {n: JsIndex(t) for n, t in files.items()}
    whole = JsIndex("\n".join(files.values()))
    rows = []
    for op, meta in reg.items():
        if EXCLUDED.match(op):
            continue
        paths = sorted(routes_reaching(submits.get(op, set()), routes, callers))
        miniapp_paths = [p for p in paths if p.startswith("/api/miniapp/")]
        called, ctx, launchers = [], "", set()
        budget = 12   # контекстов на операцию: общий помощник постановки
        for p in miniapp_paths:   # может висеть на сотне маршрутов
            sites = whole.call_sites(p)
            if sites:
                called.append(p)
                for pos in sites[:2]:
                    if budget > 0:
                        ctx += whole.context(pos)
                        budget -= 1
                    launchers.add(whole.enclosing(pos)[2])
        handler_args = set()
        for p in called:
            for h in handlers_of(p, routes):
                handler_args |= {a for a in re.findall(r"\b(dry_run|preview)\b", funcs.get(h, {}).get("src", ""))}
        screens = "".join(screen_text(indexes, p) for p in called[:4])
        preview_call = r"['\"`]/api/miniapp/[^'\"`]*(" + PREVIEW_ROUTE.pattern + r")"
        preview = bool(handler_args) or bool(re.search(preview_call, ctx, re.I)) \
            or bool(re.search(r"\b(massTargets|launchWithPreview)\s*\(", ctx)) \
            or bool(re.search(r"\b(renderFactoryNamePreview|cbReviewChanges|initFactoryReceipt)\b", screens)) \
            or bool(re.search(preview_call, screens, re.I))
        ex = execs.get(op)
        if called:
            kind = "user"
        elif bot_submits.get(op):
            kind = "bot_only"
        elif submits.get(op):
            kind = "background"   # ставит планировщик или другая операция, не человек
        else:
            kind = "orphan"       # никто не ставит: тип заменён, исполнитель оставлен для старых очередей
        rows.append({
            "op": op,
            "title": meta["description"],
            "kind": kind,
            "door": bool(called),
            "door_routes": called,
            "bot": bool(bot_submits.get(op)),
            "preview": preview,
            # askConfirm перед вызовом или кнопка «Подтвердить…», которая и
            # зовёт функцию запуска (так устроен экран с предпросмотром).
            "confirm": bool(CONFIRM_JS.search(ctx)) or any(
                n and re.search(r"Подтверд[^<]{0,40}</button>|"
                                r"onclick=\\?[\"']%s\([^<]{0,120}Подтверд" % re.escape(n), screens)
                and re.search(r"Подтверд.{0,200}%s\(|%s\(.{0,200}Подтверд" % (re.escape(n), re.escape(n)), screens, re.S)
                for n in launchers),
            "executor": bool(ex),
            "trace": bool(ex) and reaches_log(ex, funcs),
            # Повтор не задевает сделанное: точечный повтор упавших целей или
            # исполнитель, который пропускает уже отработанное по журналу.
            "retry": "retry_targets" in meta["keys"] or (bool(ex) and reaches_journal(ex, funcs)),
            "retry_targets": "retry_targets" in meta["keys"],
        })
    return rows


def _has_pdf_report(root: pathlib.Path = ROOT) -> bool:
    snap = root / "tests" / "miniapp_routes_snapshot.txt"
    return snap.exists() and "/api/miniapp/operation/{op_id}/report.pdf" in snap.read_text(encoding="utf-8")


def summary(rows: list[dict]) -> dict:
    users = [r for r in rows if r["kind"] in ("user", "bot_only")]
    n = len(users)
    return {"operations": len(rows), "launched_by_people": n,
            **{st: sum(r[st] for r in users) for st in STEPS},
            "full": sum(all(r[st] for st in STEPS) for r in users),
            **{k: sum(r["kind"] == k for r in rows) for k in ("bot_only", "background", "orphan")}}


def markdown(rows: list[dict]) -> str:
    s = summary(rows)
    n = s["launched_by_people"]
    out = [f"# Компас замысла: полный путь операций", "",
           f"Всего типов операций: {s['operations']}. Запускает человек: {n}; "
           f"ставит сам продукт в фоне: {s['background']}; никто не ставит (тип заменён, "
           f"исполнитель оставлен для старых очередей): {s['orphan']}.", "",
           "Пункт 8 замысла: без входа, предпросмотра, подтверждения, исполнения, итога по "
           "целям, повтора, отчёта и истории функция не готова. Отчёт (карточка, лог, CSV"
           + (", PDF" if _has_pdf_report() else "") + ") и история общие для всех операций"
           + ("." if _has_pdf_report() else "; PDF-отчёта по операциям нет ни у одной."), "",
           "| Звено | Есть у операций, которые запускает человек |", "|---|---|"]
    for st in STEPS:
        out.append(f"| {STEP_RU[st]} | {s[st]} из {n} |")
    out += [f"| весь путь целиком | {s['full']} из {n} |", "",
            f"Запускаются только из бота, без входа в мини-аппе: {s['bot_only']}.", "",
            "| Операция | Чего не хватает |", "|---|---|"]
    users = [r for r in rows if r["kind"] in ("user", "bot_only")]
    for r in sorted(users, key=lambda r: (-sum(not r[x] for x in STEPS if x != "retry"), r["op"])):
        miss = [STEP_RU[x] for x in STEPS if not r[x]]
        if miss:
            out.append(f"| {r['title'] or r['op']} (`{r['op']}`) | {', '.join(miss)} |")
    out += ["", "Фоновые: " + ", ".join(f"`{r['op']}`" for r in rows if r["kind"] == "background"),
            "", "Никто не ставит: " + ", ".join(f"`{r['op']}`" for r in rows if r["kind"] == "orphan")]
    return "\n".join(out) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json")
    ap.add_argument("--md")
    a = ap.parse_args(argv)
    rows = compass()
    if a.json:
        pathlib.Path(a.json).write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    md = markdown(rows)
    if a.md:
        pathlib.Path(a.md).write_text(md, encoding="utf-8")
    else:
        sys.stdout.write(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
