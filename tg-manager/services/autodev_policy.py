"""Рамки автономного разработчика Infragram (services/autodev.py). ЧИСТЫЙ модуль.

ЗАЧЕМ ОТДЕЛЬНО. Агент сам выбирает, что строить, и сам пишет код, поэтому всё,
что его ограничивает, живёт здесь, без сети и базы, и проверяется тестами
(tests/test_autodev_policy.py). Этот файл, сам агент и его тесты агент менять не
может: они в PROTECTED. Меняет их только человек через обычный PR.

Что здесь решается:
  • КУДА МОЖНО ПИСАТЬ. Только код продукта в tg-manager/ (services, bot,
    mini_app, core, database, tests), и никогда — проверки CI, хуки, деплой,
    схема базы, зависимости, правила агентов и сам агент.
  • КАКОЙ ПРАВКЕ ВЕРИТЬ. Поиск-замена должна находить ровно одно место,
    Python после правки компилируется, правка небольшая, в ней есть тест.
  • СКОЛЬКО МОЖНО ТРАТИТЬ. Дневной потолок прогонов и токенов, потолок
    открытых PR агента.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

# Ветка, которую агент открывает под каждую задачу. Писать он может только в
# ветки с этим префиксом: прод-ветку и чужие ветки клиент GitHub не трогает.
BRANCH_PREFIX = "autodev/"
PR_MARKER = "<!-- infragram-autodev -->"

ALLOWED_ROOTS = (
    "tg-manager/services/",
    "tg-manager/bot/",
    "tg-manager/mini_app/",
    "tg-manager/core/",
    "tg-manager/database/",
    "tg-manager/tests/",
)

# Запрет сильнее разрешения: путь из этого списка не правится, даже если он
# лежит внутри ALLOWED_ROOTS.
PROTECTED_PREFIXES = (
    "tg-manager/services/autodev",          # сам агент и его рамки
    "tg-manager/tests/test_autodev",        # его тесты
    "tg-manager/tests/test_no_",            # храповики качества
    "tg-manager/tests/test_every_",
    "tg-manager/tests/conftest",
    "tg-manager/tests/test_stop_reaches_every_executor_loop",
    "tg-manager/services/token_vault",      # шифрование секретов
    "tg-manager/services/ai_keys",          # ключи моделей
    "tg-manager/services/ai_providers",
    "tg-manager/core/security/",
    "tg-manager/database/migrations",
)
PROTECTED_SUFFIXES = (".session", ".env", ".sql", ".db", ".sqlite", ".pem", ".key")

MAX_FILES = 6
MAX_CHANGED_LINES = 400
# Сколько строк существующего файла правка может удалить. PR #1150 (26.12)
# бесплатная модель переписала services/bot_mesh.py целиком — 278 строк ушло,
# с ними ядро защиты от петель между ботами. Правка агента точечная: большее
# удаление — отказ, а не PR.
MAX_DELETED_LINES = 80
MAX_DELETED_SHARE = 0.34
MAX_FILE_BYTES = 400_000

# Правка, в которой встречается что-то из этого, отклоняется целиком: агенту
# не нужны ни переменные окружения (quality gate их всё равно не пустит), ни
# выход в оболочку, ни выключение проверок.
_FORBIDDEN_SNIPPETS = (
    ("os.getenv", "чтение переменных окружения вне config.py"),
    ("os.environ", "чтение переменных окружения вне config.py"),
    ("subprocess", "запуск процессов"),
    ("os.system", "запуск процессов"),
    ("eval(", "eval"),
    ("exec(", "exec"),
    ("pytest.skip", "пропуск тестов"),
    ("pytest.mark.skip", "пропуск тестов"),
    ("noqa: autodev", "обход рамок агента"),
)
# PR #1471 (30.12): `@router.inline_query()` без фильтра в intent_engine,
# чей роутер подключён раньше share_cards, перехватил бы все инлайн-запросы
# бота. Новый обработчик без фильтра — отказ.
_CATCH_ALL_RE = re.compile(
    r"@\w*router\.(message|inline_query|callback_query|chosen_inline_result|"
    r"business_message|channel_post)\(\s*\)")
_SECRET_RE = re.compile(
    r"(sk-ant-[A-Za-z0-9_-]{10,}|sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}|\d{8,10}:[A-Za-z0-9_-]{30,})")


def path_allowed(path: str) -> tuple[bool, str]:
    """Можно ли агенту менять файл. Второе — причина отказа по-русски."""
    p = str(path or "").strip()
    if not p or p.startswith("/") or "\\" in p or ".." in p.split("/"):
        return False, f"недопустимый путь: {p!r}"
    if not any(p.startswith(root) for root in ALLOWED_ROOTS):
        return False, f"{p}: вне разрешённых каталогов продукта"
    if any(p.startswith(pref) for pref in PROTECTED_PREFIXES):
        return False, f"{p}: защищённый файл (рамки, проверки или секреты)"
    if p.lower().endswith(PROTECTED_SUFFIXES):
        return False, f"{p}: защищённый тип файла"
    return True, ""


def extract_json(text: str | None) -> dict | None:
    """Первый JSON-объект из ответа модели. ЧИСТАЯ.

    Модель пишет объект в ```json```, голым текстом или с пояснением до и
    после; внутри значений бывают фигурные скобки и даже ``` (код правки).
    Поэтому не регулярка по скобкам, а разбор с каждой открывающей скобки:
    берётся первый объект, который целиком разбирается как JSON.
    """
    if not text:
        return None
    decoder = json.JSONDecoder()
    pos = text.find("{")
    tried = 0
    while pos != -1 and tried < 200:
        tried += 1
        try:
            value, _end = decoder.raw_decode(text, pos)
        except ValueError:
            pos = text.find("{", pos + 1)
            continue
        if isinstance(value, dict):
            return value
        pos = text.find("{", pos + 1)
    return None


def slugify(title: str, limit: int = 40) -> str:
    """Латинский хвост имени ветки из заголовка задачи."""
    table = str.maketrans({
        "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
        "ж": "zh", "з": "z", "и": "i", "й": "i", "к": "k", "л": "l", "м": "m",
        "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
        "ф": "f", "х": "h", "ц": "c", "ч": "ch", "ш": "sh", "щ": "sch",
        "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya"})
    s = str(title or "").lower().translate(table)
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return (s[:limit].strip("-")) or "task"


@dataclass
class EditResult:
    files: dict[str, str] = field(default_factory=dict)   # путь → новое содержимое
    errors: list[str] = field(default_factory=list)
    changed_lines: int = 0

    @property
    def ok(self) -> bool:
        return not self.errors and bool(self.files)


def _deleted_lines(old: str, new: str) -> int:
    import difflib
    return sum(1 for line in difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=0)
               if line.startswith("-") and not line.startswith("---"))


def rewrites_file(old: str | None, new: str) -> str:
    """Причина отказа, если правка выкидывает слишком много старого кода. ЧИСТАЯ."""
    if not old:
        return ""
    total = len(old.splitlines())
    gone = _deleted_lines(old, new)
    if gone > MAX_DELETED_LINES or (total >= 30 and gone > total * MAX_DELETED_SHARE):
        return (f"удалено {gone} строк из {total}: файл переписывается, а не правится "
                "точечно")
    return ""


_ASSERT_RE = re.compile(r"^\s*(assert\b|with pytest\.raises\b|pytest\.fail\b)", re.MULTILINE)


def weakens_test(path: str, old: str | None, new: str) -> str:
    """Причина отказа, если правка ослабляет существующий тест. ЧИСТАЯ.

    PR #1350 (29.12) назвался «изобретением», а на деле в существующем тесте
    два строгих assert про экран зеркала заменил одним через `or` — проверка
    перестала что-либо ловить. Агенту нельзя подгонять тесты под код: число
    проверок в существующем тестовом файле не уменьшается.
    """
    if not path.startswith("tg-manager/tests/") or not old:
        return ""
    before, after = len(_ASSERT_RE.findall(old)), len(_ASSERT_RE.findall(new))
    if after < before:
        return f"ослабляет тест: проверок было {before}, стало {after}"
    return ""


def _defined_functions(source: str) -> set[str]:
    import ast
    try:
        tree = ast.parse(source or "")
    except SyntaxError:
        return set()
    return {n.name for n in ast.walk(tree)
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def uncalled_new_functions(files: dict[str, str], originals: dict[str, str | None]) -> list[str]:
    """Новые функции продукта, которые ничто в правке не вызывает. ЧИСТАЯ.

    PR #1412 (30.12) добавил recompute_campaign_cascade в services/virtual_layer.py
    и тест на неё — но ни один код продукта её не зовёт, так что для пользователя
    не изменилось ничего (а запрос внутри ещё и не смотрел на campaign_id).
    Функция считается подключённой, если её имя встречается в продуктовом
    файле правки где-то кроме её собственного объявления. Скрытые (_name)
    функции и методы-обработчики с декоратором тоже должны быть вызваны: иначе
    это мёртвый код.
    """
    product = {p: c for p, c in files.items() if p.endswith(".py")
               and not p.startswith("tg-manager/tests/")}
    missing: list[str] = []
    for path, content in product.items():
        new = _defined_functions(content) - _defined_functions(originals.get(path) or "")
        for name in sorted(new):
            pattern = re.compile(rf"\b{re.escape(name)}\b")
            uses = sum(len(pattern.findall(c)) for c in product.values())
            defs = len(re.findall(rf"\bdef\s+{re.escape(name)}\b", "\n".join(product.values())))
            decorated = re.search(rf"@[^\n]+\n\s*(async\s+)?def\s+{re.escape(name)}\b", content)
            if uses - defs < 1 and not decorated:
                missing.append(name)
    return missing


_WORD_RE = re.compile(r"[a-zа-яё0-9_]{4,}", re.IGNORECASE)
_STOP = {"тесты", "тест", "добавить", "покрыть", "чистой", "чистую", "чистого", "логики",
         "логику", "модуля", "починить", "исправить", "сделать", "автономно", "testy"}


def _stems(title: str) -> set[str]:
    return {w.lower()[:6] for w in _WORD_RE.findall(str(title or ""))
            if w.lower() not in _STOP}


def is_repeat(title: str, done: list[str], threshold: float = 0.5) -> str:
    """Заголовок из уже сделанных, если новая задача по сути повторяет его. ЧИСТАЯ.

    С 24 по 26.12 агент четыре раза взял «тесты распада виртуального слоя»:
    влитые PR не попадали в список открытых, и модель видела ту же дыру снова.
    """
    mine = _stems(title)
    if not mine:
        return ""
    for other in done:
        theirs = _stems(other)
        if theirs and len(mine & theirs) / len(mine | theirs) >= threshold:
            return other
    return ""


def _changed_lines(old: str, new: str) -> int:
    import difflib
    return sum(1 for line in difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=0)
               if line[:1] in "+-" and not line.startswith(("+++", "---")))


def _forbidden(path: str, text: str) -> list[str]:
    """Запрещённое в НОВОМ тексте правки: опасные вызовы и секреты."""
    errs = [f"{path}: запрещено ({why}: {snippet})"
            for snippet, why in _FORBIDDEN_SNIPPETS if snippet in text]
    if _SECRET_RE.search(text):
        errs.append(f"{path}: похоже на секрет или токен")
    for kind in _CATCH_ALL_RE.findall(text):
        errs.append(f"{path}: обработчик @router.{kind}() без фильтра перехватит все апдейты "
                    "этого типа, в том числе чужие обработчики, подключённые позже; нужен фильтр")
    return errs


def apply_edits(edits: Any, originals: dict[str, str | None]) -> EditResult:
    """Применить правки модели к исходникам. ЧИСТАЯ.

    edits: [{"path", "action": "replace", "search", "replace"} |
            {"path", "action": "create", "content"}].
    originals: путь → текущее содержимое (None — файла нет).
    Проверяются только НОВЫЕ строки на запрещённое: старый код продукта может
    законно содержать os.getenv и прочее, правка его не трогает.
    """
    res = EditResult()
    if not isinstance(edits, list) or not edits:
        res.errors.append("нет правок")
        return res
    work: dict[str, str | None] = {}
    added_text: dict[str, list[str]] = {}
    for n, e in enumerate(edits, 1):
        if not isinstance(e, dict):
            res.errors.append(f"правка {n}: не объект")
            continue
        path = str(e.get("path") or "")
        ok, why = path_allowed(path)
        if not ok:
            res.errors.append(f"правка {n}: {why}")
            continue
        action = e.get("action") or ("create" if "content" in e else "replace")
        current = work[path] if path in work else originals.get(path)
        if action == "create":
            if current is not None:
                res.errors.append(f"правка {n}: {path} уже существует, нужна замена, а не создание")
                continue
            content = str(e.get("content") or "")
            if not content.strip():
                res.errors.append(f"правка {n}: пустой новый файл {path}")
                continue
            work[path] = content
            added_text.setdefault(path, []).append(content)
        elif action == "replace":
            if current is None:
                res.errors.append(f"правка {n}: файла {path} нет или он не прочитан")
                continue
            search = str(e.get("search") or "")
            replace = str(e.get("replace") or "")
            if not search:
                res.errors.append(f"правка {n}: пустой фрагмент поиска в {path}")
                continue
            count = current.count(search)
            if count != 1:
                res.errors.append(f"правка {n}: фрагмент поиска в {path} найден {count} раз, нужен ровно 1")
                continue
            work[path] = current.replace(search, replace, 1)
            added_text.setdefault(path, []).append(replace)
        else:
            res.errors.append(f"правка {n}: неизвестное действие {action!r}")
    if len(work) > MAX_FILES:
        res.errors.append(f"слишком много файлов: {len(work)} из {MAX_FILES}")
    for path, content in work.items():
        if content is None:
            continue
        for chunk in added_text.get(path, []):
            res.errors.extend(_forbidden(path, chunk))
        if path.endswith(".py"):
            try:
                compile(content, path, "exec")
            except SyntaxError as exc:
                res.errors.append(f"{path}: не компилируется ({exc.msg}, строка {exc.lineno})")
        if len(content.encode("utf-8")) > MAX_FILE_BYTES:
            res.errors.append(f"{path}: файл больше {MAX_FILE_BYTES} байт")
        why = rewrites_file(originals.get(path), content)
        if why:
            res.errors.append(f"{path}: {why}")
        res.changed_lines += _changed_lines(originals.get(path) or "", content)
        res.files[path] = content
    if res.changed_lines > MAX_CHANGED_LINES:
        res.errors.append(f"правка слишком большая: {res.changed_lines} строк из {MAX_CHANGED_LINES}")
    if work and not any(p.startswith("tg-manager/tests/") for p in work):
        res.errors.append("в правке нет теста: каждое изменение идёт с тестом, который падает без него")
    for path, content in res.files.items():
        why = weakens_test(path, originals.get(path), content)
        if why:
            res.errors.append(f"{path}: {why}")
    for name in uncalled_new_functions(res.files, originals):
        res.errors.append(f"новая функция {name} нигде в продукте не вызывается: правка ничего "
                          "не меняет для пользователя, подключи её к месту вызова")
    if res.files and all(p.startswith("tg-manager/tests/") and originals.get(p) is not None
                         for p in res.files):
        res.errors.append("правка меняет только существующие тесты и не трогает продукт: "
                          "это не задача, а подгонка проверок")
    # Дубли ошибок от повторной проверки одного и того же файла.
    res.errors = list(dict.fromkeys(res.errors))
    return res


# ── Бюджет ────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Budget:
    runs_per_day: int = 3
    tokens_per_day: int = 600_000
    max_open_prs: int = 2
    fix_attempts: int = 2


def _int(raw: Any, default: int, low: int, high: int) -> int:
    try:
        return max(low, min(high, int(str(raw).strip())))
    except (TypeError, ValueError):
        return default


def budget_from(raw: dict) -> Budget:
    """Потолки из настроек; кривое значение — значение по умолчанию. ЧИСТАЯ."""
    d = Budget()
    return Budget(
        runs_per_day=_int(raw.get("runs_per_day"), d.runs_per_day, 0, 24),
        tokens_per_day=_int(raw.get("tokens_per_day"), d.tokens_per_day, 0, 10_000_000),
        max_open_prs=_int(raw.get("max_open_prs"), d.max_open_prs, 0, 10),
        fix_attempts=_int(raw.get("fix_attempts"), d.fix_attempts, 0, 5),
    )


def spend_today(state: dict, day: str) -> tuple[int, int]:
    """(прогонов, токенов) за день из состояния агента. ЧИСТАЯ."""
    rec = (state.get("days") or {}).get(day) or {}
    return int(rec.get("runs") or 0), int(rec.get("tokens") or 0)


def can_run(state: dict, day: str, budget: Budget) -> tuple[bool, str]:
    runs, tokens = spend_today(state, day)
    if runs >= budget.runs_per_day:
        return False, f"дневной потолок прогонов: {runs} из {budget.runs_per_day}"
    if tokens >= budget.tokens_per_day:
        return False, f"дневной потолок токенов: {tokens} из {budget.tokens_per_day}"
    return True, ""


def note_spend(state: dict, day: str, *, runs: int = 0, tokens: int = 0) -> dict:
    """Новое состояние с учтённым расходом; хранит последние 14 дней. ЧИСТАЯ."""
    days = dict(state.get("days") or {})
    rec = dict(days.get(day) or {})
    rec["runs"] = int(rec.get("runs") or 0) + int(runs)
    rec["tokens"] = int(rec.get("tokens") or 0) + int(tokens)
    days[day] = rec
    keep = sorted(days)[-14:]
    out = dict(state)
    out["days"] = {k: days[k] for k in keep}
    return out
