"""Structural ratchet for direct named inline function declarations.

Uses the Mini App's existing lexer. It is a narrow architecture check, not a
JavaScript interpreter: it counts direct named classic function declarations
(including async/generator and duplicates), not assignments, IIFEs, methods,
classes or arbitrary variable bindings. New code belongs in external screen
or ES modules. Inline module scripts are refused outright in this boundary.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from html.parser import HTMLParser
from pathlib import Path
import subprocess

from services.miniapp_lazy import tokenize, top_level_functions

INDEX = "mini_app/index.html"
_JS_TYPES = frozenset({
    "", "application/ecmascript", "application/javascript",
    "application/x-ecmascript", "application/x-javascript", "text/ecmascript",
    "text/javascript", "text/javascript1.0", "text/javascript1.1",
    "text/javascript1.2", "text/javascript1.3", "text/javascript1.4",
    "text/javascript1.5", "text/jscript", "text/livescript",
    "text/x-ecmascript", "text/x-javascript",
})


class _InlineScripts(HTMLParser):
    """Collect raw executable inline script bodies, not external src or JSON."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.scripts: list[str] = []
        self.active = False
        self.buffer: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        if tag != "script":
            return
        if self.active:
            raise ValueError("вложенный script")
        self.active = True
        values = {}
        for name, value in attrs:
            if name in ("src", "type") and name in values:
                raise ValueError(f"дублированный атрибут script: {name}")
            values[name] = value
        self.buffer = None
        if "src" in values:
            return
        kind = (values.get("type") or "").strip().casefold()
        if kind == "module":
            raise ValueError("inline module: вынесите ES-модуль в отдельный файл")
        # Treat JS MIME parameters conservatively; data scripts are not code.
        if kind.split(";", 1)[0].strip() in _JS_TYPES:
            self.buffer = []

    def handle_startendtag(self, tag, attrs):
        if tag == "script":
            raise ValueError("самозакрывающийся script неоднозначен")
        super().handle_startendtag(tag, attrs)

    def handle_data(self, text):
        if self.buffer is not None:
            self.buffer.append(text)

    def handle_endtag(self, tag):
        if tag == "script" and self.active:
            if self.buffer is not None:
                self.scripts.append("".join(self.buffer))
            self.active = False
            self.buffer = None


def _script_bodies(html: str) -> list[str]:
    parser = _InlineScripts()
    parser.feed(html)
    parser.close()
    if parser.active:
        raise ValueError("незакрытый script")
    return parser.scripts


def _names_in_script(src: str) -> Counter[str]:
    # Syntax-only V8 check: no script execution, no third-party dependency.
    # A lexer alone silently accepts some malformed JavaScript.
    try:
        process = subprocess.run(
            ["node", "--check", "--input-type=commonjs"], input=src, text=True,
            capture_output=True, timeout=20, check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("не удалось проверить синтаксис inline JS (нужен Node)") from exc
    if process.returncode:
        raise ValueError("синтаксис inline JS не разобран")
    toks = tokenize(src)
    # The existing lexer does not decode escaped identifiers. Refuse these
    # uncommon top-level forms instead of accidentally omitting their names.
    if any(tok.depth == 0 and tok.kind == "p" and tok.val == "\\" for tok in toks):
        raise ValueError("экранированное имя верхнего уровня: вынесите в модуль")
    return Counter(function.name for function in top_level_functions(toks))


def inline_function_names(html: str, cache: dict[str, Counter[str]] | None = None) -> Counter[str]:
    if cache is None:
        cache = {}
    names: Counter[str] = Counter()
    for src in _script_bodies(html):
        if src not in cache:
            cache[src] = _names_in_script(src)
        names.update(cache[src])
    return names


def inline_growth(
    project: Path, git: Callable[..., str], refs: list[str], staged: bool,
) -> list[str]:
    """Compare index source, not the editable allowed-name JSON file.

    The CI convention passes an optional prior branch tip then the canonical
    tip; staged checks compare index against HEAD only. Existing inherited
    canonical additions are tolerated only if newly inherited since each
    lower prior tip and the prior tip did not deliberately delete the name.
    """
    if staged:
        refs = ["HEAD"]

    def text_at(ref):
        if not git("ls-tree", "--name-only", ref, "--", INDEX).strip():
            return None
        return git("show", f"{ref}:./{INDEX}")

    old_texts = [text_at(ref) for ref in refs]
    if staged:
        exists = bool(git("ls-files", "--stage", "--", INDEX).strip())
        current = git("show", f":./{INDEX}") if exists else None
    else:
        path = project / INDEX
        current = path.read_text(encoding="utf-8") if path.is_file() else None

    if current is None:
        return ["mini_app/index.html удалён"] if any(text is not None for text in old_texts) else []
    if old_texts and all(text == current for text in old_texts):
        return []  # no change in this file relative to any requested base

    script_cache: dict[str, Counter[str]] = {}
    counts: dict[str, Counter[str]] = {}

    def names(text):
        if text is None:
            return Counter()
        if text not in counts:
            counts[text] = inline_function_names(text, script_cache)
        return counts[text]

    def is_ancestor(ancestor, ref):
        try:
            git("merge-base", "--is-ancestor", ancestor, ref)
        except subprocess.CalledProcessError as exc:
            if exc.returncode == 1:
                return False
            raise
        return True

    before = [names(text) for text in old_texts]
    now = names(current)
    latest = git("rev-parse", refs[-1]).strip() if len(refs) > 1 else None
    inherited = (latest is not None and latest != git("rev-parse", "HEAD").strip()
                 and is_ancestor(latest, "HEAD"))

    def inherited_count(name, value):
        if not inherited or before[-1][name] < value:
            return False
        for earlier, counter in zip(refs[:-1], before[:-1]):
            old = counter[name]
            if old >= value:
                continue
            if is_ancestor(latest, earlier):
                return False
            common = git("merge-base", latest, earlier).strip()
            if names(text_at(common))[name] != old:
                return False
        return True

    growth = []
    for name, value in sorted(now.items()):
        allowed = min((counter[name] for counter in before), default=0)
        if value > allowed and not inherited_count(name, value):
            growth.append(f"{name}: {allowed} → {value}; перенесите объявление в экранный модуль")
    return growth
