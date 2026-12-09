"""Страховка от коллизий параллельных агентов: дубли определений тихо затеняют
друг друга (в Python/JS побеждает последнее), ломая функциональность без ошибки
компиляции.

Реальный случай (2026-07-16): два агента независимо определили async def
topology_links() в mini_app_api.py — второй затенил первый, роут забиндился на
неверную версию ({links} вместо {accounts,bots}), и «Карта связей» всегда
показывала «Связей пока нет». Синтаксис валиден, тесты по отдельным модулям
зелёные — поймать можно только проверкой на дубли имён.

Второй реальный случай (эта сессия): services/ecosystem_brain.py — ДВЕ
реализации auto_discover_members на уровне модуля, с НЕСОВМЕСТИМЫМ форматом
ответа ({object_type: count} против {added, skipped, total}). Все реальные
вызывающие (mini_app_api.py, bot/handlers/ecosystems.py, 4 места) рассчитаны
на первую версию, а из-за тени получали вторую — бот всегда писал «объекты
добавлены вручную» вместо честного списка, даже когда объекты реально
добавились. Прежняя проверка (test_no_duplicate_api_handlers) видела только
mini_app_api.py — этот класс дублей в остальных services/*.py, bot/**/*.py,
database/*.py проходил незамеченным. Отсюда — ratchet ниже.

Эти тесты ловят тот же класс на будущее.
"""
from __future__ import annotations

import ast
import re
from collections import Counter
from pathlib import Path
from tests.miniapp_source import api_files, api_source

ROOT = Path(__file__).resolve().parent.parent


def test_no_duplicate_api_handlers():
    """Два `async def name(request...)` в ОДНОМ модуле = затенение.

    Затенение — вопрос области видимости, а не слоя. Пока слой был одним
    файлом, «одно имя дважды» и «одна область видимости» совпадали, и
    проверка честно читала склейку всего слоя. После выноса ручек в
    `services/mini_app_*.py` совпадение кончилось: `mini_app_crm_inbound.get`
    и `mini_app_operation_timing.get` — разные функции в разных замыканиях,
    друг друга они не видят вовсе, а измеритель объявлял их дублем и краснел
    на здоровом коде. Считаем ПО ФАЙЛАМ.
    """
    dups = {}
    for path in api_files():
        names = re.findall(r"^\s{4}async def ([a-z_][\w]*)\(request",
                           path.read_text(encoding="utf-8"), re.MULTILINE)
        for name, count in Counter(names).items():
            if count > 1:
                dups[f"{path.name}:{name}"] = count
    assert not dups, (
        "Дубли хендлеров в одном модуле (затеняют друг друга, роут биндится "
        f"на последний): {dups}. Оставьте одну версию."
    )


def test_the_duplicate_rule_still_sees_a_real_shadow():
    """Пробник: измеритель, не видящий заведомого дубля, сломан сам."""
    probe = ("    async def thing(request):\n        pass\n"
             "    async def thing(request):\n        pass\n")
    names = re.findall(r"^\s{4}async def ([a-z_][\w]*)\(request", probe, re.MULTILINE)
    assert [n for n, c in Counter(names).items() if c > 1] == ["thing"], (
        "правило выше не нашло бы затенение даже в заведомом примере")


def test_no_duplicate_registered_routes():
    """Один и тот же путь+метод зарегистрирован дважды — второй add_* побеждает,
    первый хендлер недостижим."""
    src = api_source()
    routes = re.findall(r'router\.add_(get|post|put|delete)\("([^"]+)"', src)
    key = [f"{m.upper()} {p}" for m, p in routes]
    dups = {k: c for k, c in Counter(key).items() if c > 1}
    assert not dups, f"Дубли роутов (последний побеждает): {dups}"


def test_no_duplicate_js_functions():
    """Топ-уровневые function-объявления в index.html + screens/*.js не должны
    повторяться (в одной глобальной области последнее затеняет прежние)."""
    files = [ROOT / "mini_app" / "index.html"] + sorted(
        (ROOT / "mini_app" / "screens").glob("*.js"))
    names: list[str] = []
    for f in files:
        txt = f.read_text(encoding="utf-8")
        if f.suffix == ".html":
            txt = "\n".join(re.findall(r"<script[^>]*>(.*?)</script>", txt, re.S))
        # только топ-уровневые (в начале строки) объявления — вложенные хелперы
        # с общими именами (push/render) внутри своих функций законны
        names += re.findall(r"^(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(", txt,
                            re.MULTILINE)
    dups = {n: c for n, c in Counter(names).items() if c > 1}
    assert not dups, (
        f"Дубли JS-функций (index.html+screens, затеняют друг друга): {dups}. "
        "Оставьте одну версию или переименуйте."
    )


# Файлы, которые уже (законно) держат несколько объявлений с одним и тем же
# именем в РАЗНЫХ областях видимости (например, одноимённые методы в разных
# классах, или @overload) — AST-проверка ниже нарочно строже regex-версии
# выше (видит КАЖДУЮ область: модуль, класс, функцию), поэтому такие случаи
# приходится явно перечислять, а не тащить их в общий список молча.
_MODULE_DUP_ALLOWLIST: dict[str, set[str]] = {}

# `tests` здесь не «на всякий случай»: 06.11.2026 в
# tests/test_the_layout_check_can_actually_fail.py лежали ДВА определения
# `test_the_error_mark_proves_it_can_see`. Python оставляет последнее, то есть
# первое было мёртвым текстом, который выглядит как проверка, — и о том, держит
# ли оно ещё что-нибудь, никто не знал. Для теста это хуже, чем для кода:
# прогон зелёный, число проверок на глаз то же, а одной проверки нет.
# Проверка пофайловая, поэтому одинаковые имена помощников в РАЗНЫХ файлах
# (`_src`, `_body`) законны и сюда не попадают.
_WATCHED_PY_DIRS = ("services", "bot", "database", "tests")


def _iter_python_files():
    for sub in _WATCHED_PY_DIRS:
        d = ROOT / sub
        if not d.is_dir():
            continue
        for p in sorted(d.rglob("*.py")):
            if "__pycache__" in p.parts:
                continue
            yield p


def test_no_duplicate_module_level_functions_anywhere_in_backend():
    """Дубль ИМЕНИ функции на уровне МОДУЛЯ (не только в mini_app_api.py) —
    второе объявление молча тенит первое: тот же класс бага, что и дубль-
    хендлеры выше, но по всему бэкенду (services/bot/database), а не только
    в одном файле. Живой случай — см. докстринг файла (ecosystem_brain.py).
    """
    offenders: dict[str, list] = {}
    for path in _iter_python_files():
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"))
        except SyntaxError:
            continue
        names: dict[str, list[int]] = {}
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                names.setdefault(node.name, []).append(node.lineno)
        rel = str(path.relative_to(ROOT))
        allowed = _MODULE_DUP_ALLOWLIST.get(rel, set())
        for name, lines in names.items():
            if len(lines) > 1 and name not in allowed:
                offenders[f"{rel}:{name}"] = lines
    assert not offenders, (
        "Дубли имени функции на уровне модуля (второе объявление молча "
        f"тенит первое — Python не ошибается, просто теряет код): {offenders}. "
        "Оставьте одну версию (обычно вызывающие код рассчитаны только на "
        "одну — сверьте реальных вызывающих, прежде чем выбирать какую)."
    )


# ── дубли безусловных команд бота между разными хендлер-модулями ───────────
#
# Живой случай (эта сессия): bot/handlers/start.py и bot/handlers/promo_platform.py
# ОБА регистрировали безусловный @router.message(Command("cancel")). В отличие от
# дубля имени функции внутри модуля (Python молча берёт последнее объявление),
# здесь оба handler'а валидны по отдельности — побеждает порядок
# dp.include_router(...) в main.py: start.router подключается раньше
# promo_handler.router, поэтому версия promo_platform.py была на 100%
# недостижимым мёртвым кодом — оператор промо-платформы никогда не видел
# промо-специфичного текста подтверждения отмены.
#
# «Безусловный» = @router.message(Command("word")) БЕЗ дополнительных
# аргументов-фильтров (StateFilter/F.chat.type/...). Хендлер с доп. фильтром
# (bot/handlers/ranking.py: Command("cancel"), AddKeyword.waiting_keyword) —
# законно узкий, ловит команду только в своём FSM-состоянии, не конфликтует.

_BARE_COMMAND_RE = re.compile(
    r'@router\.message\(\s*Command\(\s*["\']([\w]+)["\']\s*\)\s*\)'
)

# Команды, для которых несколько «безусловных» регистраций — осознанное и
# проверенное решение (не баг): заполняется только после разбора конкретного
# случая, как /unmute (chat_guard.py — с доп. фильтром F.chat.type, значит не
# «безусловная» и сюда не попадает вовсе).
_BARE_COMMAND_ALLOWLIST: set[str] = set()


def test_no_duplicate_bare_command_across_bot_handlers():
    by_command: dict[str, list[str]] = {}
    for sub in ("bot",):
        d = ROOT / sub
        if not d.is_dir():
            continue
        for path in sorted(d.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            src = path.read_text(encoding="utf-8", errors="ignore")
            rel = str(path.relative_to(ROOT))
            for cmd in _BARE_COMMAND_RE.findall(src):
                by_command.setdefault(cmd, []).append(rel)
    offenders = {
        cmd: files for cmd, files in by_command.items()
        if len(files) > 1 and cmd not in _BARE_COMMAND_ALLOWLIST
    }
    assert not offenders, (
        "Безусловная команда бота зарегистрирована в нескольких модулях сразу "
        "(побеждает порядок dp.include_router в main.py, остальные версии — "
        f"недостижимый мёртвый код): {offenders}. Либо оставьте одну версию, "
        "либо добавьте различающий фильтр (StateFilter/F.chat.type/...) к "
        "каждой, чтобы они не конфликтовали."
    )
