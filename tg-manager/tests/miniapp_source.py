"""Исходник мини-аппа целиком: index.html плюс вынесенные экраны.

Мини-апп перестал быть одним файлом. `index.html` пилится на
`mini_app/screens/*.js` — монолит был 1.4 МБ, и каждая правка в нём рискованнее
правки в модуле. Тест, который читает ТОЛЬКО index.html, после каждого выноса
начинает падать не потому, что функциональность пропала, а потому, что она
переехала в соседний файл.

Поэтому проверки «есть ли в мини-аппе такой контрол / такая функция» должны
брать источник отсюда:

    from tests.miniapp_source import miniapp_source
    UI = miniapp_source()

Если проверка про РАЗМЕТКУ (id, onclick, структура экрана) — берите
`miniapp_html()`: разметка живёт только в index.html, и подмешивать к ней JS
незачем.
"""
from __future__ import annotations

import functools
import os as _os
import pathlib
import re as _re

ROOT = pathlib.Path(__file__).resolve().parents[1]
MINI_APP = ROOT / "mini_app"


@functools.lru_cache(maxsize=1)
def miniapp_html() -> str:
    """Только разметка — index.html как есть."""
    return (MINI_APP / "index.html").read_text(encoding="utf-8")


@functools.lru_cache(maxsize=1)
def screen_files() -> tuple[pathlib.Path, ...]:
    """Вынесенные экраны, в порядке подключения в index.html.

    Порядок важен: файлы — обычные классические скрипты, они делят одну
    глобальную область и грузятся ПОСЛЕ главного блока.
    """
    return tuple(sorted((MINI_APP / "screens").glob("*.js")))


@functools.lru_cache(maxsize=1)
def module_files() -> tuple[pathlib.Path, ...]:
    """ES-модули мини-аппа: `mini_app/*.js`, которые грузятся через `import()`.

    Третий слой фронта, помимо `index.html` и `screens/*.js`. Сюда уехали
    целые куски экранов (`project_finder.js` рисует список сеток,
    `factory_confirm.js` — подтверждение фабрики, `network_form.js` — форму
    сети). Сторож, который их не читает, объявляет пропавшим то, что просто
    переехало: так краснели карточка сети («не показывает описание») и
    фабрика каналов.

    Вендор (`vendor/`) и сам SDK Telegram сюда не входят — это чужой код.
    """
    skip = {"telegram-web-app.js", "sw.js"}
    return tuple(sorted(p for p in MINI_APP.glob("*.js") if p.name not in skip))


@functools.lru_cache(maxsize=1)
def miniapp_everything() -> str:
    """ВЕСЬ фронт мини-аппа: разметка, вынесенные экраны и ES-модули.

    Берите это, когда вопрос «есть ли такое умение в мини-аппе вообще».
    `miniapp_source()` оставлен как есть: на нём стоят сотни сторожей, часть
    из которых проверяет ОТСУТСТВИЕ, и расширение источника поменяло бы их
    смысл молча.
    """
    parts = [miniapp_source()]
    parts += [p.read_text(encoding="utf-8") for p in module_files()]
    return "\n".join(parts)


@functools.lru_cache(maxsize=1)
def miniapp_source() -> str:
    """Разметка и весь JS мини-аппа одной строкой."""
    parts = [miniapp_html()]
    parts += [p.read_text(encoding="utf-8") for p in screen_files()]
    return "\n".join(parts)


def source_of(function_name: str) -> str:
    """Файл, в котором объявлена функция, — целиком.

    Нужно там, где тест разбирает тело функции: склеенный источник для этого не
    годится, границы файлов в нём условны.
    """
    import re

    pat = re.compile(r"^(?:async )?function " + re.escape(function_name) + r"\s*\(", re.M)
    for text in (miniapp_html(), *(p.read_text(encoding="utf-8") for p in screen_files())):
        if pat.search(text):
            return text
    raise AssertionError(f"функция {function_name} не найдена ни в одном файле мини-аппа")


# ── Тело ОДНОЙ функции фронта по точным границам ─────────────────────────────
#
# Десятки тестов вычленяли кусок фронта «от маркера до маркера»:
#
#     seg = html[html.index("function accReasonHuman("):]
#     seg = seg[:seg.index("function buildAccDetail")]
#
# Пока фронт был одним файлом, это работало случайно: функции шли подряд.
# После выноса экранов второй маркер уезжает в соседний файл, и срез либо
# падает (`substring not found`), либо — что хуже — становится ПУСТЫМ или,
# наоборот, захватывает десять тысяч строк и проверка делается вакуумной:
# ровно так шесть полей аналитики «проверялись» против 10551 строки.
#
# Поэтому границы берём не по соседям, а по скобкам: сканер пропускает
# комментарии, кавычки и шаблонные строки, поэтому `'{'` в тексте и `//` внутри
# `https://` его не сбивают. Самопроверка сканера — в
# tests/test_js_function_door.py: тела всех функций фронта не перекрываются и ни
# одно не перехлёстывает в следующее объявление.


def _skip_quoted(src: str, i: int) -> int:
    """За закрывающую кавычку. Незакрытая кавычка — не строка, а апостроф."""
    quote = src[i]
    i += 1
    while i < len(src):
        c = src[i]
        if c == "\\":
            i += 2
            continue
        if c == quote:
            return i + 1
        if c == "\n":
            return i + 1
        i += 1
    return i


def _skip_template(src: str, i: int) -> int:
    """За закрывающий обратный апостроф, вместе со вставками ${...}."""
    i += 1
    while i < len(src):
        c = src[i]
        if c == "\\":
            i += 2
            continue
        if c == "`":
            return i + 1
        if c == "$" and src[i + 1:i + 2] == "{":
            i = _skip_braces(src, i + 1)
            continue
        i += 1
    return i


_EXPR_WORDS = frozenset((
    "return", "typeof", "case", "in", "of", "new", "delete", "void", "do",
    "else", "instanceof", "yield", "await",
))


def _regex_position(src: str, i: int) -> bool:
    """Косая черта на месте, где ждут выражение, открывает регексп, не деление."""
    j = i - 1
    while j >= 0 and src[j] in " \t\r\n":
        j -= 1
    if j < 0:
        return True
    if src[j] in "(,=:[!&|?{};+-*%~^<>":
        return True
    k = j
    while k >= 0 and (src[k].isalnum() or src[k] in "_$"):
        k -= 1
    return src[k + 1:j + 1] in _EXPR_WORDS


def _skip_regex(src: str, i: int) -> int:
    """За закрывающую косую черту регекспа. Внутри [...] косая — обычный символ."""
    i += 1
    in_class = False
    while i < len(src):
        c = src[i]
        if c == "\\":
            i += 2
            continue
        if c == "\n":
            return i
        if in_class:
            if c == "]":
                in_class = False
        elif c == "[":
            in_class = True
        elif c == "/":
            return i + 1
        i += 1
    return i


def _skip_braces(src: str, i: int) -> int:
    """За парную закрывающую скобку к src[i] == "{"."""
    assert src[i] == "{", src[i:i + 40]
    depth = 0
    n = len(src)
    while i < n:
        c = src[i]
        if c == "/" and i + 1 < n:
            nxt = src[i + 1]
            if nxt == "/":
                j = src.find("\n", i)
                i = n if j < 0 else j + 1
                continue
            if nxt == "*":
                j = src.find("*/", i + 2)
                i = n if j < 0 else j + 2
                continue
            # `/^https?:\\/\\//` — экранированные косые внутри регекспа выглядят
            # как начало комментария; без этой ветки сканер съедал всё до
            # конца строки и терял закрывающую скобку функции.
            if _regex_position(src, i):
                i = _skip_regex(src, i)
                continue
        if c in "\"'":
            i = _skip_quoted(src, i)
            continue
        if c == "`":
            i = _skip_template(src, i)
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    raise AssertionError("не нашли парную скобку")


def js_function(name: str) -> str:
    """Функция фронта от слова `function` до её закрывающей скобки.

    Зеркало `api_function` для JS: тест, которому нужно тело, получает ровно
    тело — ни соседей, ни пустоты.

    Берём из общего индекса (js_functions): один проход по 1,6 МБ вместо
    регекспа на каждый вызов. test_js_function_door сверяет две двери имя за
    именем, поэтому подмена индексом ничего не меняет по смыслу.
    """
    body = js_functions().get(name)
    if body is None:
        raise AssertionError(
            f"функция {name} не найдена ни в одном файле мини-аппа")
    return body


# ── Все функции фронта за один проход ───────────────────────────────────────
#
# js_function ищет имя регекспом по каждому файлу заново: 47 мс на вызов при
# 1432 функциях мини-аппа. Проверке, которая смотрит НА ВСЕ функции (например
# «на эту функцию кто-нибудь ссылается?»), это даёт больше минуты на один
# проход, и в CI такой тест превращается в налог. Один проход строит тот же
# индекс за десятые доли секунды; test_js_function_door сверяет две двери имя
# за именем, чтобы они не разъехались.


@functools.lru_cache(maxsize=1)
def js_functions() -> dict[str, str]:
    """Имя → тело, по всем файлам мини-аппа. Побеждает первое вхождение."""
    import re

    pat = re.compile(r"(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(")
    out: dict[str, str] = {}
    for text in (miniapp_html(), *(p.read_text(encoding="utf-8") for p in screen_files())):
        for m in pat.finditer(text):
            if m.group(1) in out:
                continue
            brace = text.index("{", m.end() - 1)
            try:
                out[m.group(1)] = text[m.start():_skip_braces(text, brace)]
            except AssertionError:
                # Слово `function` внутри строки или шаблона: парной скобки у
                # него нет. Пропускаем, чтобы одна такая находка не ломала
                # индекс целиком; настоящая функция тогда просто не найдётся,
                # и вызывающий тест упадёт громко.
                continue
    return out


# ── Тело функции в ЛЮБОМ файле репозитория ──────────────────────────────────
#
# api_function знает только слой мини-аппа, а срезы «от маркера до маркера»
# есть и по services/account_manager.py, services/op_worker.py и прочим. Та же
# ловушка: в test_channel_resolve_invalid_object окно было задано длиной
# (`src[i:i + 4000]`) при теле post_to_channel в 146 строк, и проверка
# «резолвим через PeerChannel» проходила на выпотрошенной функции — её
# выполняли соседи, попавшие в окно.


@functools.lru_cache(maxsize=64)
def _py_bodies(rel_path: str) -> dict[str, str]:
    """Имя -> тело для одного файла репозитория, разобранного один раз."""
    import ast

    text = (ROOT / rel_path).read_text(encoding="utf-8")
    out: dict[str, str] = {}
    for node in ast.walk(ast.parse(text)):
        if (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name not in out):
            out[node.name] = ast.get_source_segment(text, node) or ""
    return out


def py_function(rel_path: str, name: str) -> str:
    """Тело функции по ТОЧНЫМ границам (ast) в указанном файле репозитория."""
    body = _py_bodies(rel_path).get(name)
    if body is None:
        raise AssertionError(f"функция {name} не найдена в {rel_path}")
    return body


# ── Серверная сторона: API-слой тоже перестал быть одним файлом ──────────────
#
# Тот же урок, что и выше, но про сервер. `services/mini_app_api.py` разросся до
# 25 тысяч строк и пилится на `services/mini_app_*.py`. Ратчет, который читает
# ТОЛЬКО mini_app_api.py, после каждого выноса краснеет не потому, что ручка
# пропала, а потому, что она переехала — так за один вынос прокси упали три
# проверки, ни одна из которых не про прокси. Реестр маршрутов и «есть ли в API
# такая ручка» берите отсюда.

SERVICES = ROOT / "services"


@functools.lru_cache(maxsize=1)
def api_files() -> tuple[pathlib.Path, ...]:
    """Все файлы API-слоя мини-аппа: главный плюс вынесенные модули."""
    return tuple(sorted(SERVICES.glob("mini_app_*.py")))


@functools.lru_cache(maxsize=1)
def api_source() -> str:
    """Весь API-слой одной строкой."""
    return "\n".join(p.read_text(encoding="utf-8") for p in api_files())


@functools.lru_cache(maxsize=1)
def api_routes() -> frozenset[str]:
    """Пути, зарегистрированные где-либо в API-слое мини-аппа."""
    import re

    return frozenset(re.findall(
        r'app\.router\.add_(?:get|post|put|delete|patch)\("([^"]+)"', api_source()))


# Разбор API-слоя стоит дорого: один mini_app_api.py — 415 КБ, и ast.parse на
# нём занимает четверть секунды. Тесты зовут api_function сто с лишним раз,
# каждый вызов разбирал ВСЕ модули слоя заново, пока не найдёт имя, — минуты
# на полный прогон, и в CI это уже упиралось в предел по времени (прогоны
# 23.10.2026 обрывались ровно на 20м18с). Разбираем каждый модуль один раз за
# прогон и складываем в индекс «имя -> тело».


@functools.lru_cache(maxsize=1)
def _api_bodies() -> dict[str, str]:
    """Имя -> тело, по всем модулям API-слоя. Побеждает первое вхождение."""
    import ast

    out: dict[str, str] = {}
    for path in api_files():
        text = path.read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(text)):
            if (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and node.name not in out):
                out[node.name] = ast.get_source_segment(text, node) or ""
    return out


def api_function(name: str) -> str:
    """Тело функции API-слоя по ТОЧНЫМ границам (ast), в любом его модуле.

    Срез фиксированной длины и «до следующего `async def`» промахиваются на
    каждой правке выше, а привязка к файлу — на каждом выносе ручки в
    отдельный модуль. Границы знает только парсер, файл ищем сами.
    """
    body = _api_bodies().get(name)
    if body is None:
        raise AssertionError(
            f"функция {name} не найдена ни в одном модуле API-слоя")
    return body


# ── Страница в прежнем виде: index.html + модули главного скрипта ───────────
#
# Разбор монолита (16.12.2026) вынес функции главного `<script>` index.html в
# модули `mini_app/screens/app_*.js`: страница подключает их сразу после
# главного скрипта, и в браузере они делят с ним одну глобальную область.
# `miniapp_source()` склеивает index.html со ВСЕМИ экранами — для вопроса
# «есть ли это в мини-аппе». Но сторож, который до выноса судил ровно
# index.html (запрет, подсчёт, вычленение главного скрипта и прогон его в
# node), от склейки со всеми экранами меняет смысл: начинает судить чужие
# экраны. `app_html()` отдаёт ровно прежний текст страницы: тела модулей
# вклеены в конец главного скрипта, теги модулей убраны.


_APP_DIR = str(MINI_APP)
_INDEX = _os.path.join(_APP_DIR, "index.html")
_APP_TAG = _re.compile(r'\n?<script src="(screens/app_[A-Za-z0-9_\-]+\.js)"></script>')
_MAIN = _re.compile(r"<script>(.*?)</script>", _re.S)


def app_modules(html: str | None = None) -> list[str]:
    """Модули главного скрипта в порядке подключения (пути от mini_app/)."""
    if html is None:
        html = _read(_INDEX)
    return _APP_TAG.findall(html)


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def _module_body(rel: str) -> str:
    text = _read(_os.path.join(_APP_DIR, rel))
    # Директива строгого режима модуля — та же, что у главного скрипта.
    text = _re.sub(r"^'use strict';\n", "", text, count=1)
    # Шапка модуля (что в нём и почему он отдельный) — не код страницы.
    return _re.sub(r"^/\*.*?\*/\n+", "", text, count=1, flags=_re.S)


@functools.lru_cache(maxsize=4)
def _assemble(stamp: tuple) -> str:
    html = _read(_INDEX)
    mods = app_modules(html)
    if not mods:
        return html
    html = _APP_TAG.sub("", html)
    main = max(_MAIN.finditer(html), key=lambda m: len(m.group(1)))
    glued = main.group(1).rstrip("\n") + "\n" + "\n".join(_module_body(r) for r in mods)
    return html[:main.start(1)] + glued + "\n" + html[main.end(1):]


def app_html() -> str:
    """index.html с модулями главного скрипта на их прежнем месте."""
    paths = [_INDEX] + [_os.path.join(_APP_DIR, r) for r in app_modules()]
    stamp = tuple((p, _os.path.getmtime(p), _os.path.getsize(p)) for p in paths)
    return _assemble(stamp)


def shared_helpers_js() -> str:
    """Общие двери разбора, которые экраны зовут по имени: `dtOf`, `dt`,
    `exactNum`.

    Они объявлены в index.html, а экраны — отдельные файлы: проба, которая
    запускает файл экрана в своей песочнице, их не видит, и экран падал бы с
    ReferenceError там, где в браузере всё работает. Подставлять заглушки
    нельзя: проба мерила бы заглушку. Поэтому отдаём НАСТОЯЩИЙ исходник.
    """
    return "\n".join(js_function(name) for name in ("dtOf", "dt", "exactNum")) + "\n"
