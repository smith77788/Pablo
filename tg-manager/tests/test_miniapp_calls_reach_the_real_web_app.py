"""Сторож CI (S5): каждый вызов API из мини-аппа ведёт на маршрут настоящего
веб-приложения, и с нужным методом.

ЧЕМ ЭТО ОТЛИЧАЕТСЯ от test_miniapp_calls_have_routes.py. Тот разбирает
регуляркой `app.router.add_*` в mini_app_api и видит вызовы только вида
api('…') в index.html и screens/*.js. На 22.12.2026 это 747 вызовов из 1244:
вне проверки оставались все склеенные пути (api('/api/miniapp/operation/' + id
+ '/log')), все модули в mini_app/*.js и маршруты, которые регистрируются не
строкой add_get (их у настоящего приложения на ~500 больше, чем видит
регулярка). Здесь таблица маршрутов берётся у самого приложения: собираем его
так же, как прод (payment_webhook.make_app, роль all), с пулом-заглушкой.

Склейка: каждая нестроковая часть пути становится X. X после «/» — один
сегмент, X в конце после буквы — неизвестный хвост (запрос или продолжение
пути). Вызов с путём из тернарного выражения пропускается: его ветки
разбирать здесь не беремся, а пропуск виден в счётчике ниже.
"""
from __future__ import annotations

import functools
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MINI_APP = os.path.join(ROOT, "mini_app")
_SKIP_FILES = {"telegram-web-app.js", "sw.js"}  # чужой SDK; сервис-воркер не зовёт API
_CALL = re.compile(r"\b(api|fetch|EventSource)\(\s*(?=[`'\"]/api/)")
_LITERAL = re.compile(r"""([`'"])(/api/[^`'"\s]*)""")


@functools.lru_cache(maxsize=1)
def _web_routes() -> dict[str, set[str]]:
    """Маршруты приложения, собранного как в проде: шаблон → методы."""
    from services import payment_webhook
    from tests.miniapp_routes import StubPool

    app = payment_webhook.make_app(StubPool(), object(), role="all")
    out: dict[str, set[str]] = {}
    for route in app.router.routes():
        info = route.resource.get_info() if route.resource else {}
        path = info.get("path") or info.get("formatter") or info.get("prefix") or ""
        out.setdefault(path, set()).add(route.method)
    return out


def _sources() -> list[tuple[str, str]]:
    out = []
    for root, dirs, files in os.walk(MINI_APP):
        dirs[:] = sorted(d for d in dirs if d != "vendor")
        for fname in sorted(files):
            if fname.endswith((".js", ".html")) and fname not in _SKIP_FILES:
                path = os.path.join(root, fname)
                with open(path, encoding="utf-8") as fh:
                    out.append((os.path.relpath(path, MINI_APP), fh.read()))
    return out


def first_arg(text: str, i: int) -> tuple[str | None, int]:
    """Первый аргумент вызова, начиная с позиции i: строки как есть, всё
    остальное верхнего уровня — X. (None, конец), если путь — тернарное
    выражение."""
    out: list[str] = []
    depth, j, n, expr = 0, i, len(text), False
    while j < n:
        ch = text[j]
        if ch in "'\"`":
            q, k, buf = ch, j + 1, []
            while k < n and text[k] != q:
                if text[k] == "\\":
                    buf.append(text[k + 1:k + 2])
                    k += 2
                    continue
                if q == "`" and text.startswith("${", k):
                    d, k = 1, k + 2
                    while k < n and d:
                        d += (text[k] == "{") - (text[k] == "}")
                        k += 1
                    buf.append("X")
                    continue
                buf.append(text[k])
                k += 1
            if expr and depth == 0:
                out.append("X")
                expr = False
            if depth == 0:
                out.append("".join(buf))
            j = k + 1
            continue
        if ch in "([{":
            depth += 1
            expr = True
        elif ch in ")]}":
            if depth == 0:
                break
            depth -= 1
        elif depth == 0 and ch == ",":
            break
        elif depth == 0 and ch == "?":
            return None, j
        elif depth == 0 and ch == "+":
            if expr:
                out.append("X")
                expr = False
        elif not ch.isspace():
            expr = True
        j += 1
    if expr:
        out.append("X")
    return re.sub(r"X+", "X", "".join(out)), j


def _method(text: str, end: int) -> str | None:
    """Метод из объекта опций сразу после пути. GET, если опций нет;
    None, если метод задан переменной."""
    m = re.match(r"\s*,\s*\{", text[end:end + 4000])
    if not m:
        return "GET"
    j, depth = end + m.end() - 1, 0
    for k in range(j, min(len(text), j + 4000)):
        depth += (text[k] == "{") - (text[k] == "}")
        if depth == 0:
            opts = text[j:k + 1]
            break
    else:
        return None
    hit = re.search(r"\bmethod\s*:\s*['\"](\w+)['\"]", opts)
    if hit:
        return hit.group(1).upper()
    return None if re.search(r"\bmethod\b", opts) else "GET"


def calls() -> tuple[list[tuple[str, int, str | None, str]], int]:
    """(файл, строка, метод, путь) всех вызовов и число пропущенных."""
    out, skipped = [], 0
    for name, text in _sources():
        for m in _CALL.finditer(text):
            path, end = first_arg(text, m.end())
            if path is None:
                skipped += 1
                continue
            method = "GET" if m.group(1) == "EventSource" else _method(text, end)
            out.append((name, text.count("\n", 0, m.start()) + 1, method,
                        path.split("?")[0].split("#")[0]))
    return out, skipped


def matches(call: str, template: str) -> bool:
    """Путь вызова (X — неизвестная часть) против шаблона маршрута ({p} — параметр).

    Сегмент «X» — любой один сегмент; параметр маршрута принимает любой
    сегмент вызова. Последний сегмент, кончающийся на X («history» + q,
    «X» после «/»), оставляет хвост открытым: дальше могут идти ещё сегменты."""
    c, t = call.split("/"), template.split("/")
    open_tail = c[-1].endswith("X")
    if len(t) < len(c):
        return False
    for cs, ts in zip(c, t):
        if ts.startswith("{") and ts.endswith("}"):
            continue
        if cs == "X":
            continue
        rx = "".join(".*" if part == "X" else re.escape(part) for part in re.split(r"(X)", cs))
        if not re.fullmatch(rx, ts):
            return False
    return len(t) == len(c) or open_tail


def problems(routes: dict[str, set[str]], found) -> list[str]:
    bad = []
    for name, line, method, path in found:
        hit = [ms for t, ms in routes.items() if matches(path, t)]
        if not hit:
            bad.append(f"{name}:{line}: {method or '?'} {path} — маршрута нет")
        elif method and not any(method in ms for ms in hit):
            have = ", ".join(sorted(set().union(*hit) - {"HEAD", "OPTIONS"}))
            bad.append(f"{name}:{line}: {method} {path} — маршрут есть только на {have}")
    return sorted(set(bad))


def test_every_miniapp_call_reaches_a_route_of_the_real_app():
    found, _ = calls()
    bad = problems(_web_routes(), found)
    assert not bad, (
        "мини-апп зовёт то, чего в собранном приложении нет:\n  " + "\n  ".join(bad)
        + "\n\nСнаружи это «кнопка не работает»: 404/405 экран показывает как "
          "ошибку или пустоту.")


def test_every_api_string_in_the_miniapp_names_a_route():
    """Адрес, который лежит в переменной и уходит в вызов позже, вызовом выше
    не виден. Поэтому отдельно: любая строка '/api/…' в мини-аппе — начало
    хотя бы одного маршрута (метод здесь не проверить)."""
    templates = list(_web_routes())
    bad = []
    for name, text in _sources():
        for m in _LITERAL.finditer(text):
            raw = re.sub(r"\$\{[^}]*\}|\{[^}]*\}", "X", m.group(2)).split("?")[0].split("#")[0]
            closed = text[m.end():m.end() + 1] == m.group(1)
            path = raw if closed and not raw.endswith("/") else raw + "X"
            if not any(matches(path, t) for t in templates):
                bad.append(f"{name}:{text.count(chr(10), 0, m.start()) + 1}: {m.group(2)}")
    assert not bad, "строки адресов без маршрута:\n  " + "\n  ".join(sorted(set(bad)))


def test_the_guard_sees_the_whole_miniapp():
    """Пустая или куцая выборка сделала бы сторож зелёным навсегда."""
    routes = _web_routes()
    found, skipped = calls()
    files = {n for n, *_ in found}
    assert len(routes) > 1000, f"у приложения разобрано всего {len(routes)} маршрутов"
    assert len(found) > 1000, f"разобрано всего {len(found)} вызовов"
    assert skipped < len(found) // 20, f"пропущено {skipped} вызовов с путём из тернарного выражения"
    assert any("/" not in f and f.endswith(".js") for f in files), "модули mini_app/*.js не разобраны"
    assert any(f.startswith("screens") for f in files), "экраны screens/*.js не разобраны"
    assert any(p.count("X") >= 1 and "+" not in p for *_x, p in found)
    assert "/api/docs" in routes, "маршруты REST API не попали в таблицу"


def test_probe_concatenation_template_and_method():
    """Пробник на заведомо известных случаях — мерка сама проверена."""
    src = ("api('/api/miniapp/operation/' + id + '/log');\n"
           "api(`/api/miniapp/account/${a.id}/check`, {method: 'POST', body: x});\n"
           "api('/api/miniapp/flood/' + id, {method:'DELETE'});\n"
           "api('/api/miniapp/stats' + q);\n"
           "api(flag ? '/api/a' : '/api/b');\n")
    got = []
    for m in _CALL.finditer(src):
        path, end = first_arg(src, m.end())
        got.append((path, _method(src, end) if path else None))
    assert got == [("/api/miniapp/operation/X/log", "GET"),
                   ("/api/miniapp/account/X/check", "POST"),
                   ("/api/miniapp/flood/X", "DELETE"),
                   ("/api/miniapp/stats" + "X", "GET")], got
    routes = {"/api/miniapp/operation/{op_id}/log": {"GET"},
              "/api/miniapp/account/{acc_id}/check": {"GET"},
              "/api/miniapp/stats": {"GET"}}
    found = [("p.js", i + 1, m, p) for i, (p, m) in enumerate(got)]
    bad = problems(routes, found)
    assert bad == ["p.js:2: POST /api/miniapp/account/X/check — маршрут есть только на GET",
                   "p.js:3: DELETE /api/miniapp/flood/X — маршрута нет"], bad
