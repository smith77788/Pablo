"""Функциональный геном Infragram: что умеет продукт и где в это входят.

ЗАЧЕМ. 06.12.2026 правка «компактная главная» убрала плитку Хранилища в
свёрнутый блок, и владелец решил, что Хранилище удалили: в «Разделах», поиске и
боковом меню его не было никогда. Код, ручки и данные были целы — пропала
ДВЕРЬ. Ни один тест этого не заметил: проверки отвечали на вопрос «есть ли
функция», а не «может ли человек до неё дойти». Геном отвечает на второй.

ЧТО ЭТО. Машиночитаемый реестр возможностей (`functional_genome.json` рядом с
`schema.sql`), собранный из самого кода, а не написанный руками:

* плитки каталога «Разделы» (экран s-more) — раздел, подпись, описание,
  синонимы поиска, функция-открывашка, экраны, ручки API;
* вкладки модулей (SCREEN_MODULES) — функции, слитые в один модуль;
* плитки главной вне свёрнутых блоков;
* кнопки главного меню бота и команды бота.

Для каждой возможности записана ГЛУБИНА — сколько переходов от видимых корней
(каталог, видимая часть главной, нижняя панель) до её открывашки. Свёрнутый
по умолчанию блок корнем не считается: именно туда и пряталось Хранилище.

КАК ДЕРЖИТ. `tests/test_every_feature_keeps_its_door.py` сверяет код с реестром:
возможность из реестра не может молча исчезнуть, уйти глубже или потерять
ручку. Удалить возможность можно только явно — пометить её в реестре
`"retired": "<почему, кто разрешил, чем заменена>"` (правило владельца: без его
прямого разрешения функции не удаляются). Новая плитка или вкладка без записи
в реестре — тоже красное: реестр полон, иначе он врёт.

Пересобрать после осознанной правки:  python deploy/scripts/functional_genome.py --write
Записать переезды от старой выписки:   ... --write --moves-from <путь к выписке репозитория>
Проверить без записи:                  python deploy/scripts/functional_genome.py --check
План изменений продукта для PR:        ... --plan --base <коммит базы>
Раскопки потерь по истории git:        python deploy/scripts/genome_history.py

Скрипт — чистый stdlib, без импортов продукта: его зовут руками и тест.
"""
from __future__ import annotations

import ast
import collections
import json
import pathlib
import re
import sys
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parents[2]
MINI_APP = ROOT / "mini_app"
GENOME_PATH = ROOT / "functional_genome.json"
SCHEMA = 1

# Насколько возможность может уйти глубже записанного, не считаясь спрятанной.
# Один шаг — перестановка внутри модуля; два и больше — это уже «закопали».
DEPTH_SLACK = 1

_WORD = re.compile(r"[A-Za-z_$][\w$]*")
_API = re.compile(r"""['"`](/api/miniapp/[^'"`?\s]*)""")


# ── чтение исходников ──────────────────────────────────────────────────────
def _read(p: pathlib.Path) -> str:
    return p.read_text(encoding="utf-8")


def _js_files() -> list[pathlib.Path]:
    skip = {"telegram-web-app.js", "sw.js"}
    return sorted(p for p in MINI_APP.glob("*.js") if p.name not in skip) + sorted(
        (MINI_APP / "screens").glob("*.js"))


def _balanced(text: str, i: int, opening: str = "{", closing: str = "}") -> int:
    """Индекс за парной закрывающей скобкой; `i` — сразу после открывающей."""
    depth = 1
    n = len(text)
    while depth and i < n:
        c = text[i]
        if c in opening:
            depth += 1
        elif c in closing:
            depth -= 1
        i += 1
    return i


class Source:
    """Фронт мини-аппа, разобранный настолько, насколько нужно геному."""

    def __init__(self) -> None:
        self.html = _read(MINI_APP / "index.html")
        self.js = "\n".join(_read(p) for p in _js_files())
        text = self.html + "\n" + self.js
        self.bodies: dict[str, str] = {}
        # Параметры ищутся по скобкам, а не до первой «)»: у
        # botPowerConfirm(…, origin = botActionOrigin(botId, trigger)) значение
        # по умолчанию само содержит скобки, и такие функции выпадали из генома.
        for m in re.finditer(r"(?:async\s+)?function\s+([\w$]+)\s*\(", text):
            close = _balanced(text, m.end(), "(", ")")
            brace = re.match(r"\s*\{", text[close:])
            if brace:
                start = close + brace.end()
                self.bodies.setdefault(m.group(1), text[start:_balanced(text, start)])
        # Константы-карты (SCREEN_MODULES, таблицы быстрых действий): через них
        # открывашки зовутся по ссылке, а не вызовом в теле функции.
        for m in re.finditer(r"(?m)^(?:const|let|var)\s+([\w$]+)\s*=\s*[\[{(]", text):
            end = _balanced(text, m.end(), "[{(", "]})")
            self.bodies.setdefault(m.group(1), text[m.start():end])
        self.names = frozenset(self.bodies)
        # Функции экранов: в screens/*.js и во встроенных <script> страницы.
        inline = "\n".join(re.findall(r"<script>([\s\S]*?)</script>", self.html))
        self.js_functions = frozenset(
            m.group(1) for m in re.finditer(r"(?:async\s+)?function\s+([\w$]+)\s*\(",
                                            self.js + "\n" + inline))
        self.screens = self._screen_markup()
        self.pushes: dict[str, set[str]] = collections.defaultdict(set)
        for name, body in self.bodies.items():
            for sid in re.findall(r"push\('([^']+)'\)", body):
                self.pushes[name].add(sid)

    def _screen_markup(self) -> dict[str, str]:
        starts = [(m.group(1), m.start()) for m in
                  re.finditer(r'<div class="screen[^"]*" id="(s-[\w-]+)"', self.html)]
        out = {}
        for i, (sid, st) in enumerate(starts):
            end = starts[i + 1][1] if i + 1 < len(starts) else len(self.html)
            out[sid] = self.html[st:end]
        return out

    def calls(self, text: str) -> set[str]:
        return {w for w in _WORD.findall(text) if w in self.names}

    # ── видимые корни ──
    def catalogue(self) -> str:
        cat = self.screens.get("s-more", "")
        cut = cat.find("<!-- Админ-панель (только для админов) -->")
        return cat[:cut] if cut != -1 else cat

    def home_visible(self) -> str:
        """Главная без свёрнутых по умолчанию блоков <details>."""
        home = self.screens.get("s-home", "")
        return re.sub(r"<details(?![^>]*\bopen\b)[\s\S]*?</details>", "", home)

    def tabbar(self) -> str:
        i = self.html.find('<div id="tabbar">')
        if i == -1:
            return ""
        return self.html[i:_balanced(self.html, self.html.find(">", i) + 1, "<", ">") + 4000]

    def depths(self) -> dict[str, int]:
        """Глубина каждой функции от видимых корней (BFS по вызовам и экранам)."""
        # «Разделы» видны целиком (кнопки под плитками, «Баг-репорт» внизу),
        # главная — без свёрнутых блоков.
        roots = (self.calls(self.catalogue()) | self.calls(self.screens.get("s-more", ""))
                 | self.calls(self.home_visible()) | self.calls(self.tabbar()))
        seen = {r: 0 for r in roots}
        # Экраны-вкладки (боты, аккаунты, рассылки) открывает нижняя панель:
        # их функции — глубина 1, и от них обход идёт дальше. Раньше им только
        # ставилась глубина, а всё, что открывается из них, считалось
        # недостижимым (окно расписания рассылки и т.п.).
        tab_screens = ("s-bots", "s-accounts", "s-broadcasts")
        for sid in tab_screens:
            for w in self.calls(self.screens.get(sid, "")):
                seen.setdefault(w, 1)
        queue = collections.deque(sorted(seen, key=seen.__getitem__))
        opened = {"s-more", "s-home", *tab_screens}
        while queue:
            n = queue.popleft()
            nxt = self.calls(self.bodies.get(n, ""))
            for sid in self.pushes.get(n, ()):
                if sid not in opened:
                    opened.add(sid)
                    nxt |= self.calls(self.screens.get(sid, ""))
            for w in nxt:
                if w not in seen:
                    seen[w] = seen[n] + 1
                    queue.append(w)
        return seen

    def api_of(self, fn: str, hops: int = 1) -> list[str]:
        """Ручки API, к которым ходит открывашка и то, что она зовёт (1 шаг)."""
        found: set[str] = set()
        frontier, seen = {fn}, {fn}
        for _ in range(hops + 1):
            nxt: set[str] = set()
            for n in frontier:
                body = self.bodies.get(n, "")
                for sid in self.pushes.get(n, ()):
                    body += self.screens.get(sid, "")
                for p in _API.findall(body):
                    p = p.split("${")[0].rstrip("/")
                    if p.count("/") >= 3:
                        found.add(p)
                nxt |= self.calls(self.bodies.get(n, "")) - seen
            seen |= nxt
            frontier = nxt
        return sorted(found)


def _desc_map(html: str, const: str) -> dict[str, str]:
    i = html.find(f"const {const} = {{")
    if i == -1:
        return {}
    body = html[i:_balanced(html, html.find("{", i) + 1)]
    return {k: v for k, v in re.findall(r"'([^']+)'\s*:\s*'([^']*)'", body)}


def _plain(label: str) -> str:
    """Подпись без значка впереди: «💰 Продажи» → «Продажи»."""
    return re.sub(r"^[^\w«]+", "", label.strip()).strip()


def _call(onclick: str) -> str:
    """Вызов без пробелов и точки с запятой: так же нормализует мини-апп."""
    return re.sub(r"\s+", "", onclick or "").rstrip(";")


def _opener(onclick: str) -> str:
    m = re.match(r"\s*([\w$]+)", onclick)
    return m.group(1) if m else ""


# ── сборка генома из кода ─────────────────────────────────────────────────
_CONTROL = re.compile(r'<(input|select|textarea)\b([^>]*?)\bid="([A-Za-z][\w-]*)"([^>]*)>')
# Поле выбора файла — тоже элемент управления: 26.12.2026 владелец не нашёл, где
# добавить фото товара, а исчезни такой выбор файла — геном бы этого не заметил.
_SKIP_TYPES = ("hidden", "submit", "button")


def _control_title(attrs: str, markup: str, cid: str, at: int) -> str:
    """Человеческое имя поля: <label for>, обёртка <label>, placeholder, aria-label."""
    lab = re.search(r'<label[^>]*for="' + re.escape(cid) + r'"[^>]*>([\s\S]*?)</label>', markup)
    if not lab:
        st, end = markup.rfind("<label", 0, at), markup.find("</label>", at)
        if st != -1 and end != -1 and "</label>" not in markup[st:at] and end - st < 600:
            lab = re.match(r"<label[^>]*>([\s\S]*)", markup[st:end])
    if lab:
        text = _plain(" ".join(re.sub(r"<[^>]+>", " ", lab.group(1)).split()))
        if text and "${" not in text:
            return text[:60]
    m = re.search(r'(?:placeholder|aria-label|title)="([^"]+)"', attrs)
    return _plain(m.group(1))[:60] if m else ""


def _controls(src: Source, depth: dict[str, int]) -> dict[str, dict[str, Any]]:
    """Элементы управления: в разметке экранов и в шаблонах функций экранов.

    Глубина поля — глубина ближайшей открывашки его экрана (или функции, что
    его рисует). Поле без пути из видимых разделов записывается без глубины:
    тогда сторож следит только за тем, чтобы оно не исчезло.
    """
    # Главная, «Разделы» и вкладки нижней панели видны без перехода.
    screen_depth: dict[str, int] = {sid: 0 for sid in
                                    ("s-home", "s-more", "s-bots", "s-accounts", "s-broadcasts")}
    for fn, sids in src.pushes.items():
        if fn in depth:
            for sid in sids:
                screen_depth[sid] = min(screen_depth.get(sid, 99), depth[fn])
    out: dict[str, dict[str, Any]] = {}

    def put(where: str, d: int | None, m: re.Match[str], markup: str) -> None:
        attrs = m.group(2) + m.group(4)
        typ = re.search(r'type="([a-z]+)"', attrs)
        if typ and typ.group(1) in _SKIP_TYPES:
            return
        cid = m.group(3)
        f = {"kind": "control", "where": where, "control": m.group(1)
             + (f":{typ.group(1)}" if typ else ""), "title": _control_title(attrs, markup, cid, m.start()),
             "depth": d}
        # Ключ — id поля: поле, перенесённое на другой экран или в другую
        # функцию отрисовки, остаётся тем же полем (за глубиной следит diff).
        # Один id на разных экранах — разные поля, ключ уточняется местом.
        key = f"control:{cid}"
        if key in out and out[key]["where"] != where:
            key = f"control:{cid}@{where}"
        out.setdefault(key, {k: v for k, v in f.items() if v not in (None, "")})

    # Окна (<div class="mbg" id="mo-…">) стоят в разметке между экранами, но к
    # экрану перед ними не относятся: поле окна настроек бота нельзя считать
    # полем соседнего экрана. Место поля — окно, глубина — у функций, которые
    # это окно открывают.
    html = src.html
    marks = sorted([(m.start(), m.group(1)) for m in
                    re.finditer(r'<div class="screen[^"]*" id="(s-[\w-]+)"', html)]
                   + [(m.start(), m.group(1)) for m in
                      re.finditer(r'<div class="mbg[^"]*"[^>]*?\bid="([\w-]+)"', html)])
    modals = {w for _p, w in marks if not w.startswith("s-")}
    # Окно открывают по имени ('mo-x'), через константу (const M = 'mo-x') или
    # по префиксу ('mo-acc-' + kind) — все три считаются открытием окна.
    text = src.html + "\n" + src.js
    alias = {m.group(2): m.group(1) for m in
             re.finditer(r"""(?m)^\s*(?:const|let|var)\s+([\w$]+)\s*=\s*['"]([\w-]+)['"]""", text)}
    prefixes = set(re.findall(r"""['"](mo-[\w-]*-)['"]\s*\+|`(mo-[\w-]*-)\$\{""", text))
    prefixes = {a or b for a, b in prefixes}
    modal_depth: dict[str, int] = {}
    for _pos, mid in marks:
        if mid not in modals:
            continue
        keys = [f"'{mid}'"] + ([alias[mid]] if mid in alias else [])
        pref = [p for p in prefixes if mid.startswith(p)]
        ds = [depth[n] for n, b in src.bodies.items() if n in depth
              and (any(k in b for k in keys) or any(p in b for p in pref))]
        if ds:
            modal_depth[mid] = min(ds)
    for i, (st, where) in enumerate(marks):
        end = marks[i + 1][0] if i + 1 < len(marks) else len(html)
        # Встроенный скрипт — не разметка экрана: его шаблоны разбирает
        # проход по функциям ниже.
        script = html.find("<script", st, end)
        markup = html[st:script if script != -1 else end]
        d = modal_depth.get(where) if where in modals else screen_depth.get(where)
        for m in _CONTROL.finditer(markup):
            put(where, d, m, markup)
    js = {n: b for n, b in src.bodies.items() if n in src.js_functions}
    for fn, body in sorted(js.items()):
        for m in _CONTROL.finditer(body):
            put(f"js:{fn}", depth.get(fn), m, body)
    return out


# ── ИИ в работе ──────────────────────────────────────────────────────────
# Функцию можно потерять, не тронув ни одной двери: вызов модели остаётся на
# месте, но получает local_only=True или прячется под local_model_available(),
# а локальной модели нет. 27.12.2026 так за день выключился ИИ в сводке CRM,
# боте-продавце, контроле качества продаж и памяти о людях, и геном этого не
# видел. Здесь записан каждый вызов ai_gateway (chat, complete,
# describe_image): где он, для какой задачи и жив ли он. Живой вызов, который
# стал мёртвым или исчез, — потеря.
_AI_CALLS = ("chat", "complete", "describe_image")
_AI_NAMES = ("ai_gateway", "_gw", "gw", "_ai_gateway", "aig")


def _ai_calls(root: pathlib.Path) -> dict[str, dict[str, Any]]:
    """Вызовы ИИ в services/ и bot/: ключ ai:<файл>:<функция>[#n]."""
    out: dict[str, dict[str, Any]] = {}
    files = sorted([*(root / "services").rglob("*.py"), *(root / "bot").rglob("*.py")])
    for path in files:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError, OSError):
            continue
        _ai_walk(tree, path.relative_to(root).as_posix(), "<module>", False, frozenset(), out)
    return out


def _ai_walk(node: ast.AST, rel: str, fn: str, gated: bool, gates: frozenset[str],
             out: dict[str, dict[str, Any]]) -> None:
    for ch in ast.iter_child_nodes(node):
        if isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names = frozenset(t.id for a in ast.walk(ch) if isinstance(a, ast.Assign)
                              and "local_model_available" in ast.unparse(a.value)
                              for t in a.targets if isinstance(t, ast.Name))
            _ai_walk(ch, rel, ch.name, False, names, out)
            continue
        if isinstance(ch, ast.If):
            test = ast.unparse(ch.test)
            yes = not test.startswith("not ") and (
                "local_model_available" in test or bool(set(re.findall(r"\w+", test)) & gates))
            for b in ch.body:
                _ai_walk(ast.Module(body=[b], type_ignores=[]), rel, fn, gated or yes, gates, out)
            for b in ch.orelse:
                _ai_walk(ast.Module(body=[b], type_ignores=[]), rel, fn, gated, gates, out)
            continue
        f = getattr(ch, "func", None)
        if isinstance(ch, ast.Call) and isinstance(f, ast.Attribute) and f.attr in _AI_CALLS \
                and isinstance(f.value, ast.Name) and f.value.id in _AI_NAMES:
            local = any(k.arg == "local_only" and isinstance(k.value, ast.Constant)
                        and k.value.value is True for k in ch.keywords)
            task = next((ast.unparse(k.value) for k in ch.keywords if k.arg == "task"), "")
            base, i = f"ai:{rel}:{fn}", 0
            while (base + (f"#{i}" if i else "")) in out:
                i += 1
            why = "local_only" if local else ("local_model_available" if gated else "")
            out[base + (f"#{i}" if i else "")] = {"call": f.attr, "task": task,
                                                   "dead": local or gated, "why": why}
        _ai_walk(ch, rel, fn, gated, gates, out)


def scan() -> dict[str, Any]:
    src = Source()
    depth = src.depths()
    descs = _desc_map(src.html, "MODULE_DESCS")
    keywords = _desc_map(src.html, "MODULE_KEYWORDS")
    features: dict[str, dict[str, Any]] = {}

    def add(fid: str, **f: Any) -> None:
        fn = f.get("opener") or ""
        f["depth"] = depth.get(fn)
        if fn:
            f["screens"] = sorted(src.pushes.get(fn, ()))
            f["api"] = src.api_of(fn)
        features[fid] = {k: v for k, v in f.items() if v not in (None, "", [], ())}

    # 1. Каталог «Разделы»: раздел → плитки.
    cat = src.catalogue()
    sections = {k: _plain(v) for k, v in
                re.findall(r'<div class="sec" data-section="([a-z_]+)">([^<]*)</div>', cat)}
    for g in re.finditer(r'<div class="mgmt-grid" data-section="([a-z_]+)">', cat):
        nxt = cat.find('<div class="mgmt-grid"', g.end())
        body = cat[g.end(): nxt if nxt != -1 else len(cat)]
        for t in re.finditer(r'<div class="mgmt-tile"[^>]*onclick="([^"]*)"[^>]*>[\s\S]*?'
                             r'mgmt-tile-lbl">([^<]*)<', body):
            label = t.group(2).strip()
            add(f"tile:{label}", kind="catalogue_tile", section=g.group(1), title=label,
                where=f"Разделы → {sections.get(g.group(1), g.group(1))}",
                purpose=descs.get(label, ""), search_words=keywords.get(label, ""),
                entry=t.group(1).strip(), opener=_opener(t.group(1)))

    # 2. Вкладки модулей: функции, слитые в один модуль, остаются возможностями.
    sm = src.bodies.get("SCREEN_MODULES", "")
    for mod in re.finditer(r"(?m)^\s{2}(\w+):\s*\{", sm):
        block = sm[mod.end():_balanced(sm, mod.end())]
        title = re.search(r"title:\s*'([^']*)'", block)
        for tab in re.finditer(r"\{key:'([\w-]+)',\s*label:'([^']*)'[^}]*?open:\s*\(\)\s*=>\s*([\w$]+)\(", block):
            add(f"tab:{mod.group(1)}.{tab.group(1)}", kind="module_tab", module=mod.group(1),
                module_title=title.group(1) if title else "", title=tab.group(2),
                where=" → ".join(x for x in (_plain(title.group(1)) if title else "",
                                             _plain(tab.group(2))) if x),
                opener=tab.group(3))

    # 3. Плитки главной, видимые без раскрытия блоков.
    for t in re.finditer(r'class="qa-tile"[^>]*onclick="([^"]*)"[\s\S]*?qa-tile-lbl">([^<]*)<',
                         src.home_visible()):
        add(f"home:{t.group(2).strip()}", kind="home_tile", title=t.group(2).strip(), where="Главная",
            entry=t.group(1).strip(), opener=_opener(t.group(1)))

    # 4. Бот: кнопки главного меню и команды.
    kb = _read(ROOT / "bot" / "keyboards.py")
    menu = re.search(r"def main_menu\([\s\S]*?return kb\.as_markup\(\)", kb)
    for text, cb in re.findall(r'kb\.button\(text="([^"]+)",\s*callback_data=([^)]+\)?)',
                               menu.group(0) if menu else ""):
        # Ключ — то, что кнопка делает (callback), а не подпись: переименование
        # кнопки не потеря, а исчезновение действия из меню — потеря.
        features[f"bot_menu:{cb.strip()}"] = {"kind": "bot_menu_button", "title": text,
                                              "entry": cb.strip()}
    bot = "\n".join(_read(p) for p in sorted((ROOT / "bot").rglob("*.py")))
    cmds = set(re.findall(r"""Command\(\s*["'](\w+)["']""", bot))
    for group in re.findall(r"Command\(\s*commands=\[([^\]]*)\]", bot):
        cmds |= set(re.findall(r"""["'](\w+)["']""", group))
    for c in sorted(cmds):
        features[f"bot_cmd:/{c}"] = {"kind": "bot_command", "title": f"/{c}"}

    # 5. Настройки и элементы управления: поля, переключатели, списки выбора.
    # Требование владельца (25.12.2026): без его разрешения нельзя убирать
    # настройки и элементы управления. Ключ — экран и id поля: переименовать
    # подпись можно, а исчезновение поля с экрана — потеря.
    for fid, f in _controls(src, depth).items():
        features[fid] = f

    # 6. Вызовы ИИ: жив ли каждый.
    for fid, f in _ai_calls(ROOT).items():
        features[fid] = {"kind": "ai_call", "title": fid.split(":", 2)[2], **f}

    openers = sorted({f["opener"] for f in features.values() if f.get("opener")})
    return {"schema": SCHEMA,
            "about": "Функциональный геном Infragram. Собран deploy/scripts/functional_genome.py, "
                     "сторож tests/test_every_feature_keeps_its_door.py. Не править руками, кроме поля retired.",
            "features": dict(sorted(features.items())),
            # Глубина каждой открывашки: дверь может переехать (плитку убрали с
            # главной, но она есть в «Разделах»), и это не потеря.
            "opener_depth": {fn: depth.get(fn) for fn in openers}}


# ── сверка ────────────────────────────────────────────────────────────────
def load() -> dict[str, Any]:
    return json.loads(_read(GENOME_PATH))


def _routes() -> list[re.Pattern[str]]:
    snap = ROOT / "tests" / "miniapp_routes_snapshot.txt"
    pats = []
    for line in _read(snap).splitlines():
        parts = line.split()
        if len(parts) == 2:
            pats.append(re.compile("^" + re.sub(r"\\\{[^}]*\\\}", "[^/]+", re.escape(parts[1])) + "$"))
    return pats


def _route_alive(path: str, pats: list[re.Pattern[str]]) -> bool:
    """Путь из кода — префикс до шаблонной подстановки; жив, если ведёт к ручке."""
    for p in pats:
        if p.match(path) or p.pattern[1:].startswith(re.escape(path).replace("\\/", "/")):
            return True
    probe = path + "/x"
    return any(p.match(probe) or p.match(probe + "/x") for p in pats)


def _control_id(fid: str) -> str:
    return fid.split(":", 1)[1].split("@", 1)[0]


def twin(fid: str, f: dict[str, Any], rec: dict[str, Any], cur: dict[str, Any]) -> str | None:
    """Та же возможность под новым ключом: поле или вызов ИИ переименовали или перенесли.

    История проекта (раскопки 28.12.2026, deploy/scripts/genome_history.py)
    показала, что больше всего ложных тревог давали не потери, а переносы:
    поле уехало из index.html в screens/*.js и получило ключ с «@место», вызов
    ИИ suggest стал _suggest. Двойник — новая (не записанная) запись того же
    вида: у поля тот же id в другом месте или та же подпись на том же экране,
    у вызова ИИ тот же файл и та же задача (task). Подпись должна указывать на
    одного кандидата, иначе это не перенос, а догадка.
    """
    kind = f.get("kind")
    fresh = [k for k, v in cur.items() if k not in rec and v.get("kind") == kind]
    if kind == "control":
        cid = _control_id(fid)
        same_id = sorted(k for k in fresh if _control_id(k) == cid)
        if same_id:
            return same_id[0]
        title = (f.get("title") or "").strip()
        if len(title) >= 4:
            same = [k for k in fresh if (cur[k].get("title") or "").strip() == title
                    and (cur[k].get("where") == f.get("where")
                         or (len(title) >= 8 and cur[k].get("control") == f.get("control")))]
            if len(same) == 1:
                return same[0]
        return None
    if kind == "ai_call" and f.get("task"):
        rel = fid.split(":")[1]
        same = [k for k in fresh if k.split(":")[1] == rel and cur[k].get("task") == f.get("task")]
        if len(same) == 1:
            return same[0]
    return None


def changes(recorded: dict[str, Any], current: dict[str, Any],
            depths: dict[str, int]) -> list[dict[str, Any]]:
    """Что случилось с каждой записанной возможностью — одним списком событий.

    Виды: lost (исчезла или в неё нельзя войти), buried (ушла глубже, чем на
    DEPTH_SLACK), ai_off (вызов ИИ стал мёртвым), moved (дверь переехала, до
    функции по-прежнему близко), renamed (двойник под новым ключом). Первые три
    — потери, последние два — нет. Этот же разбор читают проверка, план
    изменений в PR и раскопки по истории.
    """
    rec, cur = recorded["features"], current["features"]
    out: list[dict[str, Any]] = []

    def ev(typ: str, fid: str, f: dict[str, Any], **extra: Any) -> None:
        out.append({"type": typ, "fid": fid, "kind": f.get("kind", ""),
                    "title": f.get("title", ""), **extra})

    for fid, f in rec.items():
        if f.get("retired"):
            continue
        now = cur.get(fid)
        if now is None:
            tw = twin(fid, f, rec, cur)
            if tw is not None:
                now2 = cur[tw]
                was, d2 = f.get("depth"), now2.get("depth")
                if f.get("kind") == "ai_call" and not f.get("dead") and now2.get("dead"):
                    ev("ai_off", fid, f, to=tw, why=now2.get("why"))
                elif was is not None and d2 is None:
                    ev("lost", fid, f, to=tw, was=was, note="unreachable")
                elif was is not None and d2 > was + DEPTH_SLACK:
                    ev("buried", fid, f, to=tw, was=was, now=d2)
                else:
                    ev("renamed", fid, f, to=tw)
                continue
            # Пропала дверь. Потеря ли это, решает открывашка: если до неё
            # по-прежнему близко из видимых разделов, дверь просто переехала.
            fn, was = f.get("opener"), f.get("depth")
            reach = depths.get(fn) if fn else None
            if fn and reach is not None and was is not None and reach <= was + DEPTH_SLACK:
                ev("moved", fid, f, opener=fn, was=was, now=reach)
            elif fn and reach is not None and was is not None:
                ev("buried", fid, f, opener=fn, was=was, now=reach, note="door_removed")
            else:
                ev("lost", fid, f, note="gone")
            continue
        if f.get("kind") == "ai_call" and not f.get("dead") and now.get("dead"):
            ev("ai_off", fid, f, why=now.get("why"))
            continue
        if f.get("depth") is not None:
            if now.get("depth") is None:
                ev("lost", fid, f, was=f["depth"], note="unreachable")
            elif now["depth"] > f["depth"] + DEPTH_SLACK:
                ev("buried", fid, f, was=f["depth"], now=now["depth"])
    return out


LOSS_TYPES = ("lost", "buried", "ai_off")


def diff(recorded: dict[str, Any], current: dict[str, Any],
         depths: dict[str, int] | None = None) -> dict[str, list[str]]:
    """Что пропало, ушло глубже, потеряло ручку — и что не записано.

    `depths` — глубины всех функций текущего кода (Source().depths()); нужны,
    чтобы понять, куда делась открывашка, у которой убрали дверь. `renamed` —
    не ошибка, а пояснение: поле или вызов ИИ живы под новым ключом.
    """
    rec, cur = recorded["features"], current["features"]
    if depths is None:
        depths = Source().depths()
    pats = _routes()
    lost, buried, no_api, unrecorded, bad_retired, renamed = [], [], [], [], [], []
    for fid, f in rec.items():
        if f.get("retired") and len(str(f["retired"]).strip()) < 20:
            bad_retired.append(f"{fid}: в retired нужна причина, разрешение и замена")
    for e in changes(recorded, current, depths):
        fid, title = e["fid"], e["title"]
        if e["type"] == "renamed":
            renamed.append(f"{fid} → {e['to']}")
        elif e["type"] == "ai_off":
            lost.append(f"{fid}: ИИ здесь больше не отвечает ({e.get('why')}: "
                        "вызов только для локальной модели, а её нет)")
        elif e["type"] == "lost" and e.get("note") == "unreachable":
            lost.append(f"{fid}: в неё больше нельзя войти из видимых разделов "
                        f"(была глубина {e['was']})")
        elif e["type"] == "lost":
            lost.append(f"{fid} ({title}): исчезла из кода")
        elif e["type"] == "buried" and e.get("note") == "door_removed":
            buried.append(f"{fid} ({title}): дверь убрана, а до {e['opener']} теперь "
                          f"{e['now']} шага вместо {e['was']} — функцию спрятали")
        elif e["type"] == "buried":
            buried.append(f"{fid}: глубина {e['was']} → {e['now']}")
    for fid, f in rec.items():
        now = cur.get(fid)
        if f.get("retired") or now is None:
            continue
        for path in f.get("api", ()):
            if not _route_alive(path, pats):
                no_api.append(f"{fid}: ручка {path} больше не зарегистрирована")
    for fid in cur:
        if fid not in rec:
            unrecorded.append(fid)
    return {"lost": lost, "buried": buried, "no_api": no_api,
            "unrecorded": unrecorded, "bad_retired": bad_retired, "renamed": renamed}


# Пояснения, а не ошибки: проверка не краснеет от них.
INFO_KEYS = ("renamed",)


# ── переезд дверей ────────────────────────────────────────────────────────
# Дверь функции убрали, а сама функция осталась рядом (другая плитка, вкладка
# модуля). Для продукта это не потеря, для человека — потеря: он идёт старым
# путём и не находит. Геном знает обе версии и записывает переезд; мини-апп
# показывает его один раз тем, кто этой функцией пользовался
# (mini_app/screens/door_moves.js).
DOOR_KINDS = ("catalogue_tile", "module_tab", "home_tile")
MOVE_KEEP_DAYS = 180
DOOR_MOVES_JS = MINI_APP / "screens" / "door_moves.js"
_JS_BLOCK = re.compile(r"(// <door-moves>\n)[\s\S]*?(// </door-moves>)")


def moves(old: dict[str, Any], current: dict[str, Any], depths: dict[str, int],
          today: str) -> list[dict[str, Any]]:
    """Двери из `old`, которых нет в `current`, при живой и близкой открывашке."""
    cur = current["features"]
    out = []
    for fid, f in old["features"].items():
        fn, was = f.get("opener"), f.get("depth")
        if (f.get("retired") or fid in cur or f.get("kind") not in DOOR_KINDS
                or not fn or was is None):
            continue
        reach = depths.get(fn)
        # Одна функция может быть дверью к разным местам (goTab('more') и
        # goTab('accounts')), поэтому дверь узнаём по вызову целиком.
        was_call = _call(f.get("entry") or f"{fn}()")
        doors = sorted((k, v) for k, v in cur.items()
                       if v.get("kind") in DOOR_KINDS and v.get("where")
                       and _call(v.get("entry") or f"{v.get('opener')}()") == was_call)
        if reach is None or reach > was + DEPTH_SLACK or not doors:
            continue  # это потеря или закапывание — их ловит diff, а не указатель
        to_id, to = min(doors, key=lambda d: (d[1].get("depth") or 0, d[0]))
        out.append({"id": f"{fid}>{to_id}", "opener": fn, "was": was_call,
                    "title": _plain(to.get("title") or f.get("title") or ""),
                    "from": f.get("where") or fid, "to": to["where"],
                    "entry": to.get("entry") or f"{fn}()", "since": today})
    return out


def _merge_moves(kept: list[dict[str, Any]], fresh: list[dict[str, Any]],
                 today: str) -> list[dict[str, Any]]:
    import datetime as _dt
    horizon = (_dt.date.fromisoformat(today) - _dt.timedelta(days=MOVE_KEEP_DAYS)).isoformat()
    by_id = {m["id"]: m for m in kept if m.get("since", "") >= horizon}
    for m in fresh:
        by_id.setdefault(m["id"], m)
    return sorted(by_id.values(), key=lambda m: (m["since"], m["id"]))


def door_moves_js(door_moves: list[dict[str, Any]]) -> str:
    """Блок данных для мини-аппа — ровно то, что лежит в геноме."""
    keys = ("id", "opener", "was", "title", "from", "to", "entry", "since")
    rows = [json.dumps({k: m[k] for k in keys}, ensure_ascii=False) for m in door_moves]
    return "const DOOR_MOVES = [\n" + "".join(f"  {r},\n" for r in rows) + "];\n"


def _sync_js(door_moves: list[dict[str, Any]]) -> None:
    text = _read(DOOR_MOVES_JS)
    new = _JS_BLOCK.sub(lambda m: m.group(1) + door_moves_js(door_moves) + m.group(2), text)
    if new != text:
        DOOR_MOVES_JS.write_text(new, encoding="utf-8")


def js_in_sync(genome: dict[str, Any]) -> bool:
    m = _JS_BLOCK.search(_read(DOOR_MOVES_JS))
    return bool(m) and m.group(0) == ("// <door-moves>\n" + door_moves_js(genome.get("door_moves", []))
                                       + "// </door-moves>")


def _keep_losses(old: dict[str, Any], current: dict[str, Any], depths: dict[str, int],
                 today: str) -> list[dict[str, Any]]:
    """Пересборка не имеет права забыть потерю.

    До 28.12.2026 `--write` записывал только то, что видит в коде, и любой
    агент мог «починить» красного сторожа пересборкой: пропавшая возможность
    просто исчезала из реестра, спрятанная записывалась с новой глубиной, а
    выключенный ИИ — мёртвым. Теперь потерянная, спрятанная и выключенная
    записи переносятся в новый реестр как были, и сторож остаётся красным,
    пока потерю не вернут или владелец явно её не разрешит:
    * `"retired": "<почему, кто разрешил, чем заменено>"` — возможность убрана;
    * `"accepted": "<почему, кто разрешил>"` — новое состояние принято (дверь
      глубже, вход только изнутри, ИИ только локальный). Разрешение разовое:
      пересборка записывает новое состояние и уносит причину в `accepted_log`.
    """
    log: list[dict[str, Any]] = []
    cur = current["features"]
    for e in changes(old, current, depths):
        if e["type"] not in LOSS_TYPES:
            continue
        fid = e["fid"]
        was = old["features"][fid]
        why = str(was.get("accepted") or "").strip()
        if len(why) >= 20:
            log.append({"fid": fid, "change": e["type"], "why": why, "date": today})
            continue
        cur[fid] = was
        if e.get("to") and e["to"] in cur and e["type"] != "lost":
            # Двойник спрятан или выключен: старая запись держит потерю.
            cur.pop(e["to"], None)
    return log


def write(current: dict[str, Any] | None = None, *, extra_old: dict[str, Any] | None = None,
          today: str | None = None, depths: dict[str, int] | None = None) -> dict[str, Any]:
    """Пересобрать файл, сохранив пометки retired, потери и переезды дверей.

    `extra_old` — геном другой версии кода (например, до правки, спрятавшей
    дверь), из которого тоже надо вывести переезды.
    """
    import datetime as _dt
    today = today or _dt.datetime.now(_dt.UTC).date().isoformat()
    depths = Source().depths() if depths is None else depths
    current = current or scan()
    kept: list[dict[str, Any]] = []
    fresh: list[dict[str, Any]] = []
    old_main = load() if GENOME_PATH.exists() else None
    olds = [g for g in (old_main, extra_old) if g]
    for old in olds:
        for fid, f in old["features"].items():
            if f.get("retired") and fid not in current["features"]:
                current["features"][fid] = f
        fresh += moves(old, current, depths, today)
        kept += old.get("door_moves", [])
    accepted = list(old_main.get("accepted_log", [])) if old_main else []
    if old_main:
        accepted += _keep_losses(old_main, current, depths, today)
    current["features"] = dict(sorted(current["features"].items()))
    current["door_moves"] = _merge_moves(kept, fresh, today)
    if accepted:
        current["accepted_log"] = accepted
    GENOME_PATH.write_text(json.dumps(current, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    _sync_js(current["door_moves"])
    return current


def scan_tree(tree: pathlib.Path) -> dict[str, Any]:
    """Геном другой выписки кода (старый коммит), тем же сканером."""
    global ROOT, MINI_APP
    saved = ROOT, MINI_APP
    ROOT, MINI_APP = tree / "tg-manager", tree / "tg-manager" / "mini_app"
    try:
        return scan()
    finally:
        ROOT, MINI_APP = saved


KIND_RU = {"catalogue_tile": "плитка «Разделов»", "module_tab": "вкладка модуля",
           "home_tile": "плитка главной", "control": "поле или настройка",
           "bot_command": "команда бота", "bot_menu_button": "кнопка меню бота",
           "ai_call": "вызов ИИ"}


def _name(fid: str, f: dict[str, Any]) -> str:
    title = _plain(str(f.get("title") or "")).replace("&#10;", " ")
    where = f.get("where") or ""
    label = title or fid.split(":", 1)[-1]
    if f.get("kind") == "ai_call":
        label = fid.split(":", 1)[-1]
    if where and not where.startswith("js:"):
        label += f" ({where})"
    return f"{KIND_RU.get(f.get('kind', ''), f.get('kind', ''))}: {label}"


def plan(base: dict[str, Any], current: dict[str, Any], depths: dict[str, int],
         limit: int = 25) -> str:
    """План изменений продукта для PR: не строки кода, а возможности.

    Сравнивается реестр базы (до PR) с кодом PR. Потери видны, даже если
    агент пересобрал реестр в своей ветке: база — чужая, её не перепишешь.
    """
    rec, cur = base["features"], current["features"]
    ev = changes(base, current, depths)
    groups: dict[str, list[str]] = collections.defaultdict(list)
    for e in ev:
        f = rec[e["fid"]]
        if e["type"] == "moved":
            groups["moved"].append(f"{_name(e['fid'], f)} — до функции по-прежнему {e['now']} шаг.")
        elif e["type"] == "renamed":
            groups["renamed"].append(f"{_name(e['fid'], f)} → {e['to']}")
        elif e["type"] == "buried":
            groups["buried"].append(f"{_name(e['fid'], f)} — шагов было {e['was']}, стало {e['now']}")
        elif e["type"] == "ai_off":
            groups["ai_off"].append(f"{_name(e['fid'], f)} — ИИ больше не отвечает ({e.get('why')})")
        else:
            groups["lost"].append(_name(e["fid"], f))
    twins = {e.get("to") for e in ev}
    for fid, f in cur.items():
        if fid not in rec and fid not in twins:
            groups["added"].append(_name(fid, f))
        elif fid in rec and rec[fid].get("kind") == "ai_call" and rec[fid].get("dead") \
                and not f.get("dead"):
            groups["ai_on"].append(_name(fid, f))
        elif f.get("retired") and fid in rec and not rec[fid].get("retired"):
            groups["retired"].append(f"{_name(fid, f)} — {f['retired']}")
    heads = [("lost", "❌ Потеряны"), ("buried", "⚠️ Спрятаны глубже"),
             ("ai_off", "🤖 ИИ выключен"), ("retired", "🗃 Убраны с разрешением"),
             ("added", "✅ Новые возможности"), ("ai_on", "🤖 ИИ снова работает"),
             ("moved", "🚪 Дверь переехала"), ("renamed", "✏️ Переименованы или перенесены")]
    lines = ["## План изменений продукта", ""]
    bad = sum(len(groups[k]) for k in ("lost", "buried", "ai_off"))
    if not any(groups.values()):
        lines.append("Возможности продукта не изменились.")
        return "\n".join(lines) + "\n"
    lines.append("Потерь нет." if not bad else
                 f"**Потерь: {bad}.** Их надо вернуть или получить разрешение владельца "
                 "(retired / accepted в functional_genome.json).")
    for key, head in heads:
        items = groups.get(key) or []
        if not items:
            continue
        lines += ["", f"### {head}: {len(items)}"]
        lines += [f"- {x}" for x in sorted(items)[:limit]]
        if len(items) > limit:
            lines.append(f"- … и ещё {len(items) - limit}")
    return "\n".join(lines) + "\n"


def _base_genome(rev: str) -> dict[str, Any] | None:
    import subprocess
    rel = GENOME_PATH.relative_to(ROOT.parent).as_posix()
    r = subprocess.run(["git", "-C", str(ROOT), "show", f"{rev}:{rel}"],
                       capture_output=True, text=True)
    return json.loads(r.stdout) if r.returncode == 0 else None


def main(argv: list[str]) -> int:
    if "--write" in argv:
        extra = None
        if "--moves-from" in argv:
            extra = scan_tree(pathlib.Path(argv[argv.index("--moves-from") + 1]).resolve())
        g = write(extra_old=extra)
        print(f"записано возможностей: {len(g['features'])}, переездов дверей: "
              f"{len(g['door_moves'])} → {GENOME_PATH.name}")
        return 0
    if "--plan" in argv:
        # Пояснение для PR, а не проверка: код возврата всегда 0.
        base = (_base_genome(argv[argv.index("--base") + 1]) if "--base" in argv else load())
        if base is None:
            print("## План изменений продукта\n\nВ базе ещё нет реестра функций.")
            return 0
        print(plan(base, scan(), Source().depths()), end="")
        return 0
    d = diff(load(), scan())
    for x in d.get("renamed", ()):
        print("   переименовано или перенесено:", x)
    bad = {k: v for k, v in d.items() if v and k not in INFO_KEYS}
    for k, items in bad.items():
        print(f"{k}:")
        for x in items:
            print("  ", x)
    if not bad:
        print("геном сходится с кодом")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
