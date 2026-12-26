"""Функциональный геном Infragram: что умеет продукт и где в это входят.

ЗАЧЕМ. 06.12.2026 правка «компактная главная» убрала плитку Хранилища в
свёрнутый блок, и владелец решил, что Хранилище удалили: в «Разделах», поиске и
боковом меню его не было никогда. Код, ручки и данные были целы — пропала
ДВЕРЬ. Ни один тест этого не заметил: проверки отвечали на вопрос «есть ли
функция», а не «может ли человек до неё дойти». Геном — эвристический сторож второго вопроса, не доказательство runtime-доступа.
Восстановленные двери дополнительно проверяются настоящими сценариями Mini App.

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
Пересборка не стирает активные записи и не пересаживает эталон глубже.
policy_blocked_api — точное исключение для проверенного запрета приватности,
историческая связь сохраняется; вернуть её без отдельной проверки нельзя.
Пометка retired сама по себе не является подтверждением разрешения владельца.
Проверить без записи:                  python deploy/scripts/functional_genome.py --check

Скрипт — чистый stdlib, без импортов продукта: его зовут руками и тест.
"""
from __future__ import annotations

import collections
from html.parser import HTMLParser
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

# Reviewed exact policy transition, not a general exemption for missing API.
# Owner 24 Dec: no sensitive data to external models. Keep the historical
# dependency and require an explicit reviewed change to this list to restore it.
POLICY_BLOCKED_DEPENDENCIES = {
    "tile:Нарратив": {"/api/miniapp/channels"},
}

# Reviewed false-positive edge from the static call graph: the analytics
# route remains on the actual Vault door after moving its renderer out of
# index.html. Keep the historical association and verify its real destination.
RELOCATED_API_DEPENDENCIES = {
    "tab:audience.segments": {"/api/miniapp/vault/analytics": ("tile:Хранилище", "openVault")},
}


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


class _BoundedDiv(HTMLParser):
    """Find the real matching closing div, not a balance of angle brackets."""
    def __init__(self, text: str, wanted: str) -> None:
        super().__init__(convert_charrefs=False)
        self.text = text
        self.wanted = wanted
        self.line_offsets = [0]
        self.line_offsets.extend(m.end() for m in re.finditer(r"\n", text))
        self.stack: list[tuple[str | None, int]] = []
        self.bounds: tuple[int, int] | None = None

    def _at(self) -> int:
        line, column = self.getpos()
        return self.line_offsets[line - 1] + column

    def handle_starttag(self, tag, attrs):
        if tag == "div":
            self.stack.append((dict(attrs).get("id"), self._at()))

    def handle_endtag(self, tag):
        if tag != "div" or not self.stack:
            return
        ident, start = self.stack.pop()
        if ident == self.wanted:
            end = self.text.find(">", self._at())
            if self.bounds is not None:
                raise ValueError(f"duplicate DOM id: {ident}")
            if end != -1:
                self.bounds = (start, end + 1)


def _bounded_div(text: str, ident: str) -> str:
    parser = _BoundedDiv(text, ident)
    parser.feed(text)
    parser.close()
    if parser.bounds is None:
        return ""
    start, end = parser.bounds
    return text[start:end]


class Source:
    """Фронт мини-аппа, разобранный настолько, насколько нужно геному."""

    def __init__(self) -> None:
        self.html = _read(MINI_APP / "index.html")
        self.js = "\n".join(_read(p) for p in _js_files())
        text = self.html + "\n" + self.js
        self.bodies: dict[str, str] = {}
        for m in re.finditer(r"(?:async\s+)?function\s+([\w$]+)\s*\([^)]*\)\s*\{", text):
            self.bodies.setdefault(m.group(1), text[m.end():_balanced(text, m.end())])
        # Константы-карты (SCREEN_MODULES, таблицы быстрых действий): через них
        # открывашки зовутся по ссылке, а не вызовом в теле функции.
        for m in re.finditer(r"(?m)^(?:const|let|var)\s+([\w$]+)\s*=\s*[\[{(]", text):
            end = _balanced(text, m.end(), "[{(", "]})")
            self.bodies.setdefault(m.group(1), text[m.start():end])
        self.names = frozenset(self.bodies)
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
        return _bounded_div(self.html, "tabbar")

    def depths(self) -> dict[str, int]:
        """Глубина каждой функции от видимых корней (BFS по вызовам и экранам)."""
        roots = self.calls(self.catalogue()) | self.calls(self.home_visible()) | self.calls(self.tabbar())
        seen = {r: 0 for r in roots}
        queue = collections.deque(roots)
        opened = {"s-more", "s-home"}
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
        # Экраны-вкладки (боты, аккаунты, рассылки) открывает нижняя панель.
        for sid in ("s-bots", "s-accounts", "s-broadcasts"):
            for w in self.calls(self.screens.get(sid, "")):
                seen.setdefault(w, 1)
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


def _opener(onclick: str) -> str:
    m = re.match(r"\s*([\w$]+)", onclick)
    return m.group(1) if m else ""


# ── сборка генома из кода ─────────────────────────────────────────────────
def scan() -> dict[str, Any]:
    src = Source()
    depth = src.depths()
    descs = _desc_map(src.html, "MODULE_DESCS")
    keywords = _desc_map(src.html, "MODULE_KEYWORDS")
    features: dict[str, dict[str, Any]] = {}

    def put(fid: str, feature: dict[str, Any]) -> None:
        if fid in features:
            raise ValueError(f"duplicate feature id: {fid}")
        features[fid] = feature

    def add(fid: str, **f: Any) -> None:
        fn = f.get("opener") or ""
        f["depth"] = depth.get(fn)
        if fn:
            f["screens"] = sorted(src.pushes.get(fn, ()))
            f["api"] = src.api_of(fn)
        put(fid, {k: v for k, v in f.items() if v not in (None, "", [], ())})

    # 1. Каталог «Разделы»: раздел → плитки.
    cat = src.catalogue()
    for g in re.finditer(r'<div class="mgmt-grid" data-section="([a-z_]+)">', cat):
        nxt = cat.find('<div class="mgmt-grid"', g.end())
        body = cat[g.end(): nxt if nxt != -1 else len(cat)]
        for t in re.finditer(r'<div class="mgmt-tile"[^>]*onclick="([^"]*)"[^>]*>[\s\S]*?'
                             r'mgmt-tile-lbl">([^<]*)<', body):
            label = t.group(2).strip()
            add(f"tile:{label}", kind="catalogue_tile", section=g.group(1), title=label,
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
                opener=tab.group(3))

    # 3. Плитки главной, видимые без раскрытия блоков.
    for t in re.finditer(r'class="qa-tile"[^>]*onclick="([^"]*)"[\s\S]*?qa-tile-lbl">([^<]*)<',
                         src.home_visible()):
        add(f"home:{t.group(2).strip()}", kind="home_tile", title=t.group(2).strip(),
            entry=t.group(1).strip(), opener=_opener(t.group(1)))

    # 4. Бот: кнопки главного меню и команды.
    kb = _read(ROOT / "bot" / "keyboards.py")
    menu = re.search(r"def main_menu\([\s\S]*?return kb\.as_markup\(\)", kb)
    for text, cb in re.findall(r'kb\.button\(text="([^"]+)",\s*callback_data=([^)]+\)?)',
                               menu.group(0) if menu else ""):
        # Ключ — то, что кнопка делает (callback), а не подпись: переименование
        # кнопки не потеря, а исчезновение действия из меню — потеря.
        put(f"bot_menu:{cb.strip()}", {"kind": "bot_menu_button", "title": text,
                                     "entry": cb.strip()})
    bot = "\n".join(_read(p) for p in sorted((ROOT / "bot").rglob("*.py")))
    cmds = set(re.findall(r"""Command\(\s*["'](\w+)["']""", bot))
    for group in re.findall(r"Command\(\s*commands=\[([^\]]*)\]", bot):
        cmds |= set(re.findall(r"""["'](\w+)["']""", group))
    for c in sorted(cmds):
        features[f"bot_cmd:/{c}"] = {"kind": "bot_command", "title": f"/{c}"}

    openers = sorted({f["opener"] for f in features.values() if f.get("opener")})
    return {"schema": SCHEMA,
            "about": "Функциональный геном Infragram. Собран deploy/scripts/functional_genome.py, "
                     "сторож tests/test_every_feature_keeps_its_door.py. Не править руками, кроме проверенных полей retired и policy_blocked_api.",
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


def _exact_get_route(path: str) -> bool:
    snap = ROOT / "tests" / "miniapp_routes_snapshot.txt"
    return any(line.split() == ["GET", path] for line in _read(snap).splitlines())


def _route_alive(path: str, pats: list[re.Pattern[str]]) -> bool:
    """Путь из кода — префикс до шаблонной подстановки; жив, если ведёт к ручке."""
    for p in pats:
        if p.match(path) or p.pattern[1:].startswith(re.escape(path).replace("\\/", "/")):
            return True
    probe = path + "/x"
    return any(p.match(probe) or p.match(probe + "/x") for p in pats)


def diff(recorded: dict[str, Any], current: dict[str, Any],
         depths: dict[str, int] | None = None) -> dict[str, list[str]]:
    """Что пропало, ушло глубже, потеряло ручку — и что не записано.

    `depths` — глубины всех функций текущего кода (Source().depths()); нужны,
    чтобы понять, куда делась открывашка, у которой убрали дверь.
    """
    rec, cur = recorded["features"], current["features"]
    if depths is None:
        depths = Source().depths()
    pats = _routes()
    lost, buried, no_api, unrecorded, bad_retired, changed_door = [], [], [], [], [], []
    for fid, f in rec.items():
        # A policy-bound door cannot evade the same-id validation by moving,
        # renaming or retiring it; these transitions need an explicit review.
        if "policy_blocked_api" in f and (fid not in cur or f.get("retired")):
            changed_door.append(f"{fid}: нельзя переносить или снимать дверь с блокировкой API без проверки")
            continue
        if f.get("retired"):
            if len(str(f["retired"]).strip()) < 20:
                bad_retired.append(f"{fid}: в retired нужна причина, разрешение и замена")
            if fid in cur:
                bad_retired.append(f"{fid}: ранее снятая возможность снова обнаружена; снимите retired после проверки")
            continue
        for path in f.get("api", ()):
            if not _route_alive(path, pats):
                no_api.append(f"{fid}: ручка {path} больше не зарегистрирована")
        now = cur.get(fid)
        if now is None:
            # Пропала дверь. Потеря ли это, решает открывашка: если до неё
            # по-прежнему близко из видимых разделов, дверь просто переехала.
            fn, was = f.get("opener"), f.get("depth")
            reach = depths.get(fn) if fn else None
            # A heuristic call-graph edge is not a replacement door. Require
            # a concrete current feature with the same action, not just a
            # function name still found somewhere in markup or JavaScript.
            equivalent = any(
                c.get("opener") == fn and c.get("entry") == f.get("entry")
                and c.get("depth") is not None and was is not None
                and c["depth"] <= was + DEPTH_SLACK
                and set(f.get("api", ())) <= set(c.get("api", ()))
                for c in cur.values()
            ) if fn and f.get("entry") else False
            if equivalent:
                continue
            if fn and reach is not None and was is not None and reach > was + DEPTH_SLACK:
                buried.append(f"{fid} ({f.get('title', '')}): дверь убрана, а до {fn} теперь "
                              f"{reach} шага вместо {was} — функцию спрятали")
            else:
                lost.append(f"{fid} ({f.get('title', '')}): исчезла из кода")
            continue
        if any(f.get(field) != now.get(field) for field in ("kind", "opener", "entry")):
            changed_door.append(f"{fid}: действие входа изменилось")
        missing = set(f.get("api", ())) - set(now.get("api", ()))
        blocked = f.get("policy_blocked_api", {})
        # No blanket approval by a hand-edited manifest: only reviewed exact
        # feature and dependency, still registered, absent in current live door.
        allowed = POLICY_BLOCKED_DEPENDENCIES.get(fid, set())
        if not isinstance(blocked, dict) or any(
            path not in allowed or path not in missing or not isinstance(reason, str)
            or len(reason.strip()) < 30 for path, reason in blocked.items()
        ):
            changed_door.append(f"{fid}: неверная или устаревшая причина блокировки API")
            blocked = {}
        relocated = set()
        for path, (target, opener) in RELOCATED_API_DEPENDENCIES.get(fid, {}).items():
            prior_target = rec.get(target, {})
            current_target = cur.get(target, {})
            if (path in missing and path in prior_target.get("api", ())
                    and path in current_target.get("api", ())
                    and prior_target.get("opener") == current_target.get("opener") == opener
                    and not prior_target.get("retired") and _exact_get_route(path)):
                relocated.add(path)
        if missing - set(blocked) - relocated:
            changed_door.append(f"{fid}: изменились связи с API — нужна проверка")
        if f.get("depth") is not None:
            if now.get("depth") is None:
                lost.append(f"{fid}: в неё больше нельзя войти из видимых разделов "
                            f"(была глубина {f['depth']})")
            elif now["depth"] > f["depth"] + DEPTH_SLACK:
                buried.append(f"{fid}: глубина {f['depth']} → {now['depth']}")
    for fid in cur:
        if fid not in rec:
            unrecorded.append(fid)
    return {"lost": lost, "buried": buried, "no_api": no_api,
            "unrecorded": unrecorded, "bad_retired": bad_retired, "changed_door": changed_door}


def write(current: dict[str, Any] | None = None) -> dict[str, Any]:
    """Пересобрать файл, сохранив пометки retired у удалённых осознанно."""
    current = current or scan()
    if GENOME_PATH.exists():
        recorded = load()
        violations = {k: v for k, v in diff(recorded, current).items() if k != "unrecorded" and v}
        if violations:
            raise ValueError("refusing to overwrite active registry: " + "; ".join(
                item for items in violations.values() for item in items))
        old = recorded["features"]
        for fid, f in old.items():
            if f.get("retired") or fid not in current["features"]:
                current["features"][fid] = f
                continue
            # Never let a series of --write calls ratchet the reference
            # deeper one step at a time, or forget a previously recorded API.
            now = current["features"][fid]
            if f.get("depth") is not None:
                now["depth"] = min(now.get("depth", f["depth"]), f["depth"])
            if f.get("api"):
                now["api"] = sorted(set(now.get("api", ())) | set(f["api"]))
            if f.get("policy_blocked_api"):
                now["policy_blocked_api"] = f["policy_blocked_api"]
        current["features"] = dict(sorted(current["features"].items()))
    GENOME_PATH.write_text(json.dumps(current, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return current


def main(argv: list[str]) -> int:
    if "--write" in argv:
        try:
            g = write()
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        print(f"записано возможностей: {len(g['features'])} → {GENOME_PATH.name}")
        return 0
    d = diff(load(), scan())
    bad = {k: v for k, v in d.items() if v}
    for k, items in bad.items():
        print(f"{k}:")
        for x in items:
            print("  ", x)
    if not bad:
        print("геном сходится с кодом")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
