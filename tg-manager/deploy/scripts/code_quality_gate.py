"""Архитектурные барьеры: заморозка монолитов и чистота нового кода.

Четыре проверки, каждая падает с ненулевым кодом выхода.

1. МОНОЛИТЫ НЕ РАСТУТ. `database/db.py` и каждый файл `bot/handlers/**.py`
   больше 25 КБ записаны в `deploy/monolith_sizes.json` со своим размером в
   байтах. Файл не может стать больше записанного. Хендлер, которого нет в
   списке, не может перейти порог 25 КБ. Новый код выносится в доменные пакеты
   (`core/`, `database/repos/`, `services/`), а старая точка входа делегирует.
   Уменьшился файл — `--shrink-baseline` записывает новый, меньший размер;
   увеличить записанный размер этот скрипт не умеет намеренно.

2. В ДОБАВЛЕННЫХ СТРОКАХ (diff против базы) нет:
   * `TODO` / `FIXME` / `XXX` — незаконченная работа не уезжает в ветку,
     которая автодеплоится в прод;
   * `pass` вне `except` и вне `@abstractmethod`; пустое тело класса-исключения
     (`class Boom(Exception): pass`) — не заглушка и разрешено;
   * прямого `os.getenv` / `os.environ` вне `config.py`, тестов и
     `deploy/scripts/` — настройки читаются в одном месте.

3. БЮДЖЕТ MINI APP — конфигурационные потолки total и index_html нельзя
   повышать. Существующий перерасход остаётся долгом; отдельная проверка
   фактически передаваемых байтов обязательна.

4. ИМЕНОВАННЫЕ INLINE-ФУНКЦИИ — новые объявления уровня script уходят
   в отдельные модули; проверяется сам index.html против Git-базы.

Запуск:
    python deploy/scripts/code_quality_gate.py --base origin/<ветка>   # CI, pre-push
    python deploy/scripts/code_quality_gate.py --base <before> --base origin/<деплойная>
                                                                     # CI, push ветки
    python deploy/scripts/code_quality_gate.py --staged                # pre-commit
    python deploy/scripts/code_quality_gate.py --sizes-only            # только монолиты
"""
from __future__ import annotations

import argparse
import ast
import io
import json
import re
import subprocess
import sys
import tokenize
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2]
BASELINE = PROJECT / "deploy" / "monolith_sizes.json"
HANDLER_LIMIT = 25 * 1024
FROZEN_FILES = ("database/db.py",)
HANDLERS_DIR = "bot/handlers"
# Куда выносится код из db.py: тот же порог, иначе вынос просто переносит
# монолит в новый файл. Файл, перенесённый целиком из замороженного, вписывается
# в baseline своим размером (`--freeze-new`) и дальше тоже только уменьшается.
WATCHED_DIRS = (HANDLERS_DIR, "database/repos", "core")

_MARKER_RE = re.compile(r"\b(TODO|FIXME|XXX)\b")
_ENV_RE = re.compile(r"\bos\s*\.\s*(getenv|environ)\b")
# Явное разрешение на строке с причиной: `# quality-gate: allow-env — <почему>`.
# Без причины не действует. Нужно там, где окружение не читают как настройку,
# а фильтруют целиком (окружение дочернего процесса без секретов).
_ENV_WAIVER_RE = re.compile(r"#\s*quality-gate:\s*allow-env\s*[—–-]\s*\S")
_ENV_EXEMPT_PREFIXES = ("tests/", "deploy/scripts/")
_ENV_EXEMPT_FILES = frozenset({"config.py"})


@dataclass(frozen=True)
class Violation:
    path: str
    line: int
    rule: str
    text: str

    def render(self) -> str:
        where = f"{self.path}:{self.line}" if self.line else self.path
        return f"{where}: [{self.rule}] {self.text}"


# ── 1. Монолиты ─────────────────────────────────────────────────────────────


def tracked_sizes(root: Path) -> dict[str, int]:
    """Текущие размеры замороженных файлов и всех хендлеров."""
    out: dict[str, int] = {}
    for rel in FROZEN_FILES:
        path = root / rel
        if path.is_file():
            out[rel] = path.stat().st_size
    for watched in WATCHED_DIRS:
        top = root / watched
        if top.is_dir():
            for path in sorted(top.rglob("*.py")):
                out[path.relative_to(root).as_posix()] = path.stat().st_size
    return out


def load_baseline(path: Path = BASELINE) -> dict[str, int]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return {str(k): int(v) for k, v in data["sizes"].items()}


def check_sizes(sizes: Mapping[str, int], baseline: Mapping[str, int]) -> list[Violation]:
    found: list[Violation] = []
    for rel, size in sorted(sizes.items()):
        if rel in baseline:
            limit = baseline[rel]
            if size > limit:
                found.append(Violation(rel, 0, "монолит растёт",
                                       f"{size} байт при замороженных {limit} (+{size - limit}). "
                                       "Вынесите новый код в core/, database/repos/ или services/ "
                                       "и оставьте здесь тонкий вызов."))
        elif rel in FROZEN_FILES or size > HANDLER_LIMIT:
            found.append(Violation(rel, 0, "новый монолит",
                                   f"{size} байт, порог хендлера {HANDLER_LIMIT}. "
                                   "Разделите файл на модули."))
    return found


def shrink_baseline(sizes: Mapping[str, int], baseline: Mapping[str, int]) -> dict[str, int]:
    """Новый baseline: размеры только уменьшаются, удалённые файлы выпадают."""
    return {rel: min(limit, sizes[rel]) for rel, limit in baseline.items() if rel in sizes}


def freeze_new(sizes: Mapping[str, int], baseline: Mapping[str, int],
               paths: list[str]) -> dict[str, int]:
    """Вписать в baseline новые файлы (вынос из монолита) их текущим размером."""
    out = dict(baseline)
    for rel in paths:
        if rel in out:
            raise SystemExit(f"{rel} уже заморожен: размер можно только уменьшать")
        if rel not in sizes:
            raise SystemExit(f"{rel}: файла нет среди отслеживаемых ({', '.join(WATCHED_DIRS)})")
        out[rel] = sizes[rel]
    return out


def write_baseline(sizes: Mapping[str, int], path: Path = BASELINE) -> None:
    payload = {
        "comment": ("Замороженные размеры в байтах. Уменьшать можно "
                    "(code_quality_gate.py --shrink-baseline), увеличивать нельзя."),
        "sizes": dict(sorted(sizes.items())),
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


# ── 2. Добавленные строки ───────────────────────────────────────────────────


_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def parse_added_lines(diff: str) -> dict[str, set[int]]:
    """{путь от корня проекта: номера добавленных строк} из `git diff -U0`."""
    out: dict[str, set[int]] = {}
    current: str | None = None
    for raw in diff.splitlines():
        if raw.startswith("+++ "):
            target = raw[4:].strip()
            current = None if target == "/dev/null" else target.removeprefix("b/")
            continue
        match = _HUNK_RE.match(raw)
        if match and current is not None:
            start = int(match.group(1))
            count = int(match.group(2)) if match.group(2) is not None else 1
            out.setdefault(current, set()).update(range(start, start + count))
    return out


def _is_abstract(fn: ast.AST) -> bool:
    for dec in getattr(fn, "decorator_list", ()):
        name = dec.attr if isinstance(dec, ast.Attribute) else getattr(dec, "id", "")
        if name == "abstractmethod":
            return True
    return False


def _is_exception_class(cls: ast.ClassDef) -> bool:
    for base in cls.bases:
        name = base.attr if isinstance(base, ast.Attribute) else getattr(base, "id", "")
        if name.endswith(("Error", "Exception", "Warning")) or name in ("BaseException",):
            return True
    return False


def forbidden_pass_lines(source: str) -> set[int]:
    """Строки с `pass`, который выглядит заглушкой."""
    tree = ast.parse(source)
    allowed: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler) or (
                isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and _is_abstract(node)):
            allowed.update(s.lineno for s in node.body if isinstance(s, ast.Pass))
        if isinstance(node, ast.ClassDef) and _is_exception_class(node):
            allowed.update(s.lineno for s in node.body if isinstance(s, ast.Pass))
    return {n.lineno for n in ast.walk(tree) if isinstance(n, ast.Pass)} - allowed


def comment_lines(source: str) -> dict[int, str]:
    """{номер строки: текст комментария}. Строковые литералы — не комментарии."""
    out: dict[int, str] = {}
    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.type == tokenize.COMMENT:
                out[tok.start[0]] = tok.string
    except (tokenize.TokenError, SyntaxError):
        return out
    return out


def code_without_strings(source: str) -> dict[int, str]:
    """{номер строки: код без строковых литералов и комментариев}."""
    out: dict[int, list[str]] = {}
    try:
        for tok in tokenize.generate_tokens(io.StringIO(source).readline):
            if tok.type in (tokenize.STRING, tokenize.COMMENT) or tok.type == getattr(
                    tokenize, "FSTRING_MIDDLE", -1):
                continue
            out.setdefault(tok.start[0], []).append(tok.string)
    except (tokenize.TokenError, SyntaxError):
        return {}
    return {no: " ".join(parts) for no, parts in out.items()}


def _env_exempt(rel: str) -> bool:
    # The merge pre-commit hook can report repository-relative paths, while
    # the standalone/CI gate normally reports paths relative to tg-manager.
    # Only normalize this exact project prefix; service files remain guarded.
    rel = rel.removeprefix("tg-manager/")
    return rel in _ENV_EXEMPT_FILES or rel.startswith(_ENV_EXEMPT_PREFIXES)


def check_new_code(rel: str, source: str, added: Iterable[int]) -> list[Violation]:
    added = set(added)
    if not added:
        return []
    lines = source.splitlines()
    found: list[Violation] = []
    try:
        bad_pass = forbidden_pass_lines(source)
    except SyntaxError as exc:
        return [Violation(rel, exc.lineno or 0, "синтаксис", str(exc.msg))]
    comments = comment_lines(source)
    code = code_without_strings(source)
    for no in sorted(added):
        if not 1 <= no <= len(lines):
            continue
        text = lines[no - 1]
        comment = comments.get(no, "")
        if _MARKER_RE.search(comment):
            found.append(Violation(rel, no, "TODO/FIXME", text.strip()))
        if no in bad_pass:
            found.append(Violation(rel, no, "pass-заглушка", text.strip()))
        if (not _env_exempt(rel) and _ENV_RE.search(code.get(no, ""))
                and not _ENV_WAIVER_RE.search(comment)):
            found.append(Violation(rel, no, "os.getenv вне config.py", text.strip()))
    return found


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=PROJECT, check=True,
                          capture_output=True, text=True).stdout


def collect_diff(base: str | None, staged: bool) -> str:
    scope = ["--", "."]
    if staged:
        return _git("diff", "--cached", "-U0", "--no-color", "--relative", "--diff-filter=AM", *scope)
    merge_base = _git("merge-base", base or "HEAD", "HEAD").strip()
    return _git("diff", "-U0", "--no-color", "--relative", "--diff-filter=AM",
                merge_base, *scope)


def added_lines_against(bases: Iterable[str | None], staged: bool) -> dict[str, set[int]]:
    """Строки, новые относительно КАЖДОЙ базы.

    ЗАЧЕМ НЕСКОЛЬКО БАЗ. Push ветки, в которую только что влили деплойную
    ветку (merge-коммит «Merge branch '<деплойная>' into …»), сравнивался с
    `github.event.before` — прежней вершиной этой же ветки. В такой diff
    попадает всё, что пришло из деплойной ветки, то есть чужой код: 16.12.2026
    на merge-коммите 1a95765 гейт насчитал 19 «нарушений», и ни одно не было
    написано в этой ветке (проверено: против вершины деплойной ветки — 0).
    Красный гейт без своей вины приучает его игнорировать.

    Строка считается новой, только если её нет ни в одной базе: против
    `before` отсекается старое своей ветки, против деплойной — чужое влитое.
    Номера строк в обоих diff относятся к одной и той же рабочей копии,
    поэтому пересечение множеств корректно.
    """
    result: dict[str, set[int]] | None = None
    for base in bases:
        added = parse_added_lines(collect_diff(base, staged))
        if result is None:
            result = added
            continue
        result = {rel: lines & added.get(rel, set()) for rel, lines in result.items()}
        result = {rel: lines for rel, lines in result.items() if lines}
    return result or {}


def _read_new_side(rel: str, staged: bool) -> str:
    if staged:
        return _git("show", f":./{rel}")
    return (PROJECT / rel).read_text(encoding="utf-8")


# Не переписываем зафиксированный бюджет Mini App при каждом новом экране.
# Старый перерасход — долг, а не новое разрешение на увеличение потолка.
_MINI_BUDGET_PATH = "deploy/miniapp_budget.json"
_OWNER_TOTAL = 1_281_024


def _mini_limits(text: str) -> dict[str, int]:
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("бюджет должен быть объектом")
    limits = {}
    for key in ("total", "index_html"):
        value = data.get(key)
        if type(value) is not int or value <= 0:
            raise ValueError(f"{key}: ожидаются положительные целые байты")
        limits[key] = value
    if limits["index_html"] > limits["total"]:
        raise ValueError("index_html превышает total")
    return limits


def _budget_text_at(ref: str) -> str | None:
    if not _git("ls-tree", "--name-only", ref, "--", _MINI_BUDGET_PATH).strip():
        return None
    return _git("show", f"{ref}:./{_MINI_BUDGET_PATH}")


def _is_ancestor(ancestor: str, ref: str) -> bool:
    try:
        _git("merge-base", "--is-ancestor", ancestor, ref)
    except subprocess.CalledProcessError as exc:
        if exc.returncode == 1:
            return False
        raise
    return True


def _inherited_deploy_limit(refs: list[str], texts: list[str | None],
                            key: str, value: int) -> bool:
    # На push самого канона HEAD == deploy: рост сравнивается с before.
    # При слиянии feature-ветки разрешено сохранить только новый чужой долг
    # из канона, если ветка до merge сама не уменьшала этот потолок.
    if len(refs) < 2 or texts[-1] is None:
        return False
    latest = _git("rev-parse", refs[-1]).strip()
    if (latest == _git("rev-parse", "HEAD").strip()
            or not _is_ancestor(latest, "HEAD") or _mini_limits(texts[-1])[key] != value):
        return False
    for earlier, text in zip(refs[:-1], texts[:-1]):
        if text is None:
            continue
        old = _mini_limits(text)[key]
        if old >= value:
            continue
        # Уже унаследованная вершина не является НОВЫМ чужим ростом.
        if _is_ancestor(latest, earlier):
            return False
        common = _git("merge-base", latest, earlier).strip()
        common_text = _budget_text_at(common)
        if common_text is None or _mini_limits(common_text)[key] != old:
            return False
    return True


def _owner_raise(text: str) -> dict[str, int]:
    """Потолки, которые владелец поднял сам, записью рядом с числами.

    Рост потолка без владельца запрещён. Когда владелец решает поднять его,
    решение пишется в бюджет: ``"owner_raise": {"total": <байты>,
    "date": "ГГГГ-ММ-ДД", "why": "<что решил владелец>"}``. Запись видна в
    диффе рядом с числом и разрешает ровно это значение, не больше.
    """
    data = json.loads(text)
    raise_ = data.get("owner_raise") if isinstance(data, dict) else None
    if not isinstance(raise_, dict):
        return {}
    date, why = raise_.get("date"), raise_.get("why")
    if not (isinstance(date, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", date)
            and isinstance(why, str) and why.strip()):
        return {}
    return {key: value for key in ("total", "index_html")
            if type(value := raise_.get(key)) is int and value > 0}


def check_miniapp_budget_ratchet(bases: list[str | None], staged: bool) -> list[Violation]:
    refs = ["HEAD"] if staged else [base or "HEAD" for base in bases]
    texts = [_budget_text_at(ref) for ref in refs]
    if staged:
        exists = bool(_git("ls-files", "--stage", "--", _MINI_BUDGET_PATH).strip())
    else:
        exists = (PROJECT / _MINI_BUDGET_PATH).is_file()
    if not exists:
        if any(text is not None for text in texts):
            return [Violation(_MINI_BUDGET_PATH, 0, "бюджет Mini App отсутствует",
                              "Нельзя удалять существующие потолки.")]
        return []
    try:
        now = _mini_limits(_read_new_side(_MINI_BUDGET_PATH, staged))
        old = [_mini_limits(text) for text in texts if text is not None]
    except (ValueError, TypeError) as exc:
        return [Violation(_MINI_BUDGET_PATH, 0, "бюджет Mini App некорректен", str(exc))]
    owner = _owner_raise(_read_new_side(_MINI_BUDGET_PATH, staged))
    found = []
    for key in ("total", "index_html"):
        limit = min((previous[key] for previous in old),
                    default=_OWNER_TOTAL if key == "total" else now[key])
        # Цифра, уже пришедшая из канона без увеличения в этой ветке, не
        # обвиняет её за чужой merge. Когда канон уменьшается, его новый
        # потолок сразу входит в min и старую цифру вернуть нельзя.
        if now[key] > limit and _inherited_deploy_limit(refs, texts, key, now[key]):
            limit = now[key]
        if now[key] > limit and owner.get(key) == now[key]:
            limit = now[key]
        if now[key] > limit:
            found.append(Violation(_MINI_BUDGET_PATH, 0, "бюджет Mini App растёт",
                                   f"{key}: {limit} → {now[key]} Б; сокращайте код, не потолок."))
    return found


def check_miniapp_inline_ratchet(bases: list[str | None], staged: bool) -> list[Violation]:
    # The CLI starts from deploy/scripts; the helper imports the existing
    # service lexer by its real project path, never from the compared checkout.
    source_root = str(Path(__file__).resolve().parents[2])
    if source_root not in sys.path:
        sys.path.insert(0, source_root)
    from deploy.scripts.miniapp_inline_guard import INDEX, inline_growth

    refs = [base or "HEAD" for base in bases]
    try:
        growth = inline_growth(PROJECT, _git, refs, staged)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        return [Violation(INDEX, 0, "inline JS не разобран", str(exc))]
    return [Violation(INDEX, 0, "новая inline-функция", text) for text in growth]


def run(base: str | list[str] | None, staged: bool, sizes_only: bool) -> list[Violation]:
    found = check_sizes(tracked_sizes(PROJECT), load_baseline())
    if sizes_only:
        return found
    bases: list[str | None] = list(base) if isinstance(base, list) and base else [
        base if isinstance(base, str) else None]
    found.extend(check_miniapp_budget_ratchet(bases, staged))
    found.extend(check_miniapp_inline_ratchet(bases, staged))
    for rel, added in sorted(added_lines_against(bases, staged).items()):
        if rel.endswith(".py"):
            found.extend(check_new_code(rel, _read_new_side(rel, staged), added))
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--base", action="append",
                      help="git-ссылка, против которой считать новые строки; можно "
                           "несколько раз — тогда новая строка та, что новая против всех")
    mode.add_argument("--staged", action="store_true", help="проверять индекс (pre-commit)")
    mode.add_argument("--sizes-only", action="store_true")
    mode.add_argument("--shrink-baseline", action="store_true")
    mode.add_argument("--freeze-new", nargs="+", metavar="PATH",
                      help="вписать файлы, вынесенные из монолита, их текущим размером")
    args = parser.parse_args(argv)
    if args.freeze_new:
        write_baseline(freeze_new(tracked_sizes(PROJECT), load_baseline(), args.freeze_new))
        return 0
    if args.shrink_baseline:
        write_baseline(shrink_baseline(tracked_sizes(PROJECT), load_baseline()))
        print("OK: baseline монолитов уменьшен до текущих размеров")
        return 0
    found = run(args.base, args.staged, args.sizes_only)
    for v in found:
        print(v.render(), file=sys.stderr)
    if found:
        print(f"QUALITY GATE: нарушений {len(found)}", file=sys.stderr)
        return 1
    if args.sizes_only:
        print("OK: размеры монолитов; без базы потолки и inline-объявления Mini App не проверены")
    else:
        print("OK: монолиты, потолки и inline-объявления Mini App не выросли, в новом коде нет TODO, pass-заглушек и os.getenv")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
