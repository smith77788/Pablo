"""Гейт: фронт не читает поля ЭЛЕМЕНТОВ списка, которых бэкенд не кладёт.

`test_api_contract_keys` стережёт верхний уровень ответа (`d.foo`). Уровнем
ниже защиты не было — и там нашлось две поломки подряд:

* «Пул прокси» читал `p.account_count` и `p.latency_ms`: ключ `proxies` в ответе
  есть, а этих полей у строк нет. Счётчик аккаунтов не показывался никогда,
  «Средняя задержка» всегда была «—», график задержек всегда рисовал «нет
  данных» — при живой колонке `latency_avg_ms`.
* «Разведка рекламы» читала `c.channel_username` / `c.placements_count` /
  `c.avg_er` и `a.advertiser_name` / `a.total_placements` / `a.avg_spend`, а
  бэкенд клал `username` / `subscribers` / `er_rate` и `username` / `placements`
  / `last_seen`. Из пяти полей совпадало ОДНО. Экран вечно показывал
  «@undefined · 0 размещений · ER 0.0%» — и выглядел как «данных пока нет».

Оба раза поломка молчала: пустое значение неотличимо от отсутствия данных.

Третья поломка нашлась, когда гейт научился ВЫВОДИТЬ форму из запроса. Ответы
вида `[dict(r) for r in rows]`, `[{**dict(r), 'created_at': …} …]` и просто
`{"items": rows}` (домашний `_safe_fetch` сам приводит строки к словарям)
считались динамическими и не сравнивались вовсе — а имена полей у них не
динамические: их задаёт список выборки, который лежит в той же функции.
Сравнимых ключей стало 32 вместо 11, и в новой части обнаружилось, что «Топики узла» рисуют
`#${t.tg_thread_id}`, а запрос этой колонки не выбирал: справа в каждой строке
стояла одинокая решётка. Колонка в таблице есть (`bm_node_threads.tg_thread_id`),
и именно по ней топик находят в группе, — поэтому починка на стороне запроса.

**Точность важнее полноты.** Проверяем только строго сопоставимые пары: ответ
собран как литеральный список литеральных словарей (`"key": [ {...} for r in
rows ]`), а фронт делает `d.key` и сразу `.map(v => ...)`. Всё динамическое
(`dict(row)`, `**stats`, сборка в сервисе) пропускаем — иначе гейт начнёт врать,
а «детектор, дающий десятки находок в зрелом коде, почти всегда сломан»
(CLAUDE.md).
"""
from __future__ import annotations

import ast
import pathlib
import re
from tests.miniapp_source import api_files, api_source

_ROOT = pathlib.Path(__file__).resolve().parents[1]
_API_SRC = api_source()


def _frontend_js() -> str:
    html = (_ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")
    js = "\n".join(re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>",
                              html, re.DOTALL))
    for f in sorted((_ROOT / "mini_app" / "screens").glob("*.js")):
        js += "\n" + f.read_text(encoding="utf-8")
    return js


_JS = _frontend_js()

# Поля, которые фронт может читать законно, не получив их от этого эндпоинта.
_ALLOWED: set[tuple[str, str]] = set()


def _literal_item_keys(node: ast.AST) -> set[str] | None:
    """Ключи элемента, если значение — список литеральных словарей.

    Понимает и `[{...} for r in rows]`, и `[{...}, {...}]`. Возвращает None,
    когда форма динамическая — такие пары гейт не разбирает.
    """
    if isinstance(node, ast.ListComp):
        elt = node.elt
    elif isinstance(node, ast.List) and node.elts:
        elt = node.elts[0]
    else:
        return None
    if not isinstance(elt, ast.Dict):
        return None
    keys = set()
    for k in elt.keys:
        if not (isinstance(k, ast.Constant) and isinstance(k.value, str)):
            return None  # **spread или вычисляемый ключ — форма динамическая
        keys.add(k.value)
    return keys or None


def _sql_text(node: ast.AST) -> str:
    """Текст запроса, собранный ПО ДЕРЕВУ. `\x00` — место подстановки.

    Резать исходник нельзя: `ast.walk` выдаёт и f-строку, и её внутренние
    куски по отдельности, а запрос бывает склеен через `+` из двух выражений.
    Обе ошибки эта мерка уже совершала в других файлах (см. CLAUDE.md).
    """
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else "\x00"
    if isinstance(node, ast.JoinedStr):
        return "".join(_sql_text(v) for v in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _sql_text(node.left) + _sql_text(node.right)
    return "\x00"


def _split_top_level(text: str) -> list[str]:
    """Разбить по запятым ВЕРХНЕГО уровня: `COALESCE(a, b)` — один элемент."""
    out: list[str] = []
    depth = 0
    cur: list[str] = []
    for ch in text:
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
        if ch == "," and depth == 0:
            out.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    if "".join(cur).strip():
        out.append("".join(cur))
    return out


def _select_list_names(sql: str) -> set[str] | None:
    """Имена колонок выдачи, или None — если хоть одно не определяется точно.

    Имя колонки в ответе задаёт Postgres, и угадывать его за него нельзя:
    `AS x` — это `x`, `t.col` — это `col`, одинокое `col` — это `col`, а вот
    выражение без псевдонима (`COUNT(*)`, `a || b`) имя получает по своим
    правилам. Такой запрос мерка не разбирает вовсе — лучше не сравнить, чем
    обвинить фронт в чужом имени.
    """
    text = " ".join(sql.split())
    if "\x00" in text:
        return None                     # подстановка: списка выборки не видно
    # Последний SELECT вне скобок: после CTE форму задаёт именно он.
    start = None
    for m in re.finditer(r"(?i)\bselect\b", text):
        head = text[:m.start()]
        if head.count("(") == head.count(")"):
            start = m
    if start is None:
        return None
    rest = text[start.end():]
    rest = re.sub(r"(?i)^\s*distinct\s+on\s*\([^)]*\)", "", rest)
    rest = re.sub(r"(?i)^\s*distinct\b", "", rest)
    depth = 0
    end = None
    for i, ch in enumerate(rest):
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth -= 1
        elif depth == 0 and rest[i:i + 6].upper() == " FROM ":
            end = i
            break
    if end is None:
        return None
    names = set()
    for item in _split_top_level(rest[:end]):
        it = item.strip()
        if not it or it == "*" or it.endswith(".*"):
            return None                 # SELECT * — форму задаёт таблица
        alias = re.search(r"(?i)\s+AS\s+\"?([a-z_]\w*)\"?$", it)
        if alias:
            names.add(alias.group(1).lower())
        elif re.fullmatch(r"[A-Za-z_]\w*\.([A-Za-z_]\w*)", it):
            names.add(it.split(".")[1].lower())
        elif re.fullmatch(r"[A-Za-z_]\w*", it):
            names.add(it.lower())
        else:
            return None
    return names or None


def _rows_query(fn: ast.AST, var: str) -> str | None:
    """Запрос, которым в этой функции получена переменная `var`."""
    for node in ast.walk(fn):
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1):
            continue
        target = node.targets[0]
        if not (isinstance(target, ast.Name) and target.id == var):
            continue
        call = node.value
        if isinstance(call, ast.Await):
            call = call.value
        if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                and call.func.attr == "fetch" and call.args):
            return _sql_text(call.args[0])
    return None


def _sql_item_keys(fn: ast.AST, node: ast.AST) -> set[str] | None:
    """Поля элемента для `[dict(r) for r in rows]` и `[{**dict(r), …} …]`.

    Эти две формы гейт раньше считал динамическими и не сравнивал вообще — а
    имена полей у них не динамические: их задаёт список выборки запроса,
    который лежит в той же функции. Так из-под защиты выпадала треть
    списочных ручек, и ровно в этой трети нашлась ещё одна «#» без номера.
    """
    if not (isinstance(node, ast.ListComp) and len(node.generators) == 1):
        return None
    elt, gen = node.elt, node.generators[0]
    if not isinstance(gen.iter, ast.Name) or gen.ifs:
        return None

    def is_dict_of_row(call: ast.AST) -> bool:
        return (isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
                and call.func.id == "dict" and len(call.args) == 1
                and isinstance(call.args[0], ast.Name))

    extra: set[str] = set()
    if isinstance(elt, ast.Dict):
        spreads = 0
        for key, value in zip(elt.keys, elt.values):
            if key is None:
                if not is_dict_of_row(value):
                    return None
                spreads += 1
            elif isinstance(key, ast.Constant) and isinstance(key.value, str):
                extra.add(key.value)
            else:
                return None
        if spreads != 1:
            return None
    elif not is_dict_of_row(elt):
        return None

    sql = _rows_query(fn, gen.iter.id)
    if not sql:
        return None
    names = _select_list_names(sql)
    return (names | extra) if names else None


def _rows_var_keys(fn: ast.AST, node: ast.AST) -> set[str] | None:
    """Поля элемента, когда в ответ уходит ПЕРЕМЕННАЯ со строками запроса.

    Домашний помощник слоя `_safe_fetch` сам делает `[dict(r) for r in rows]`,
    поэтому ручка пишет просто `{"items": rows}` — и для гейта это выглядело
    динамикой, хотя список выборки лежит рядом. Так из-под защиты выпадали
    двадцать два ключа, среди них списки кампаний, воронок, ключевых слов и
    журнала ЛС.

    Две оговорки, без которых вывод соврёт:

      * поля, ДОПИСАННЫЕ после запроса (`r["sent_at"] = …isoformat()` и
        подобное), добавляются к множеству: иначе честный `sent_at` выглядел бы
        чтением несуществующего поля;
      * если переменной присваивают больше одного раза или дописывают ключ
        невычислимым именем, форма не выводится вовсе.
    """
    if not isinstance(node, ast.Name):
        return None
    var = node.id
    sql = None
    assigns = 0
    for n in ast.walk(fn):
        if not (isinstance(n, ast.Assign) and len(n.targets) == 1
                and isinstance(n.targets[0], ast.Name)
                and n.targets[0].id == var):
            continue
        assigns += 1
        call = n.value
        if isinstance(call, ast.Await):
            call = call.value
        if not isinstance(call, ast.Call):
            continue
        name = (call.func.id if isinstance(call.func, ast.Name)
                else getattr(call.func, "attr", ""))
        if name == "_safe_fetch" and len(call.args) >= 2:
            sql = _sql_text(call.args[1])
        elif name == "fetch" and call.args:
            sql = _sql_text(call.args[0])
    if sql is None or assigns != 1:
        return None
    names = _select_list_names(sql)
    if not names:
        return None

    # Дописанные поля: `for r in rows: r["x"] = …`
    for n in ast.walk(fn):
        if not (isinstance(n, ast.For) and isinstance(n.iter, ast.Name)
                and n.iter.id == var and isinstance(n.target, ast.Name)):
            continue
        item = n.target.id
        for sub in ast.walk(n):
            if not (isinstance(sub, (ast.Assign, ast.AugAssign))):
                continue
            targets = sub.targets if isinstance(sub, ast.Assign) else [sub.target]
            for t in targets:
                if not (isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name)
                        and t.value.id == item):
                    continue
                key = t.slice
                if isinstance(key, ast.Constant) and isinstance(key.value, str):
                    names.add(key.value)
                else:
                    return None
    return names


def _answers() -> list[tuple[ast.AST, ast.Dict]]:
    """Пары «функция — словарь ответа», где функция — САМАЯ внутренняя.

    Ручки объявлены внутри `setup_routes`, и обход сверху видел бы каждый
    ответ дважды — в том числе в области, где нужного запроса нет.
    """
    out: list[tuple[ast.AST, ast.Dict]] = []

    def walk(node: ast.AST, fn: ast.AST | None) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                walk(child, child)
                continue
            if (isinstance(child, ast.Call) and isinstance(child.func, ast.Name)
                    and child.func.id == "_json_resp" and child.args
                    and isinstance(child.args[0], ast.Dict) and fn is not None):
                out.append((fn, child.args[0]))
            walk(child, fn)

    for path in api_files():
        walk(ast.parse(path.read_text(encoding="utf-8")), None)
    return out


def _response_item_shapes() -> dict[str, set[str]]:
    """`ключ ответа` → множество полей элемента, для литеральных форм.

    Ключи-омонимы отбрасываются. `accounts`, `bots`, `users` и т.п. возвращают
    ДЕСЯТКИ эндпоинтов, и у части из них форма динамическая (`dict(row)`).
    Сопоставлять `.map()` фронта с литеральной формой ОДНОГО из них — прямой
    путь к ложным обвинениям: первая же версия гейта дала 40 «находок», все
    из-за этой коллизии. Поэтому ключ участвует, только если КАЖДЫЙ его
    производитель литеральный: тогда множество полей полное и сравнимое.
    """
    known: dict[str, set[str]] = {}
    dynamic: set[str] = set()
    for fn, answer in _answers():
        for k, v in zip(answer.keys, answer.values):
            if not (isinstance(k, ast.Constant) and isinstance(k.value, str)):
                continue
            keys = (_literal_item_keys(v) or _sql_item_keys(fn, v)
                    or _rows_var_keys(fn, v))
            if keys:
                known.setdefault(k.value, set()).update(keys)
            else:
                dynamic.add(k.value)
    return {k: v for k, v in known.items() if k not in dynamic}


def _callback_body(src: str, arrow_end: int) -> str:
    """Тело стрелочной функции внутри `.map(` — по БАЛАНСУ скобок, а не окном
    фиксированной длины. Окно в 1200 символов вылезало за конец колбэка и
    приписывало списку поля из соседнего кода (так `reports[].report_id`
    попал в находки, хотя читается в ответе совсем другого эндпоинта)."""
    depth = 1          # мы уже внутри скобки, открытой у `.map(`
    i = arrow_end
    n = len(src)
    while i < n and depth > 0:
        c = src[i]
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        i += 1
    return src[arrow_end:i]


def _fields_read_on(resp_key: str) -> set[tuple[str, str]]:
    """(поле, фрагмент) — что фронт читает у элементов `d.<resp_key>`.

    Ловим обе распространённые записи: `d.key.map(v => ...)` и
    `const xs = d.key||[]; ... xs.map(v => ...)`.
    """
    found: set[tuple[str, str]] = set()
    for m in re.finditer(
            rf"(?:d|r|res|resp)\.{re.escape(resp_key)}\s*(?:\|\|\s*\[\])?\s*"
            rf"\.map\(\s*(\w+)\s*=>", _JS):
        var = m.group(1)
        body = _callback_body(_JS, m.end())
        for f in re.finditer(rf"\b{re.escape(var)}\.(\w+)\b", body):
            found.add((f.group(1), body[:160]))
    # Форма «через переменную»: const advs = d.key||[]; advs.map(a=>...)
    # Сюда же относится общая дверь `listOf(d, 'key')`: имя ключа стоит в её
    # ВТОРОМ аргументе, и до 30.11.2026 разбор его не читал — каждый список,
    # переведённый на `listOf` ради страниц, пропадал из сопоставления, и
    # порог гейта приходилось опускать. Держатель может быть и глобалом
    # (`IH_REC = listOf(d,'recovery')`), поэтому объявление необязательно.
    holders: list[tuple[str, str]] = []
    for m in re.finditer(
            rf"(?:const|let|var)\s+(\w+)\s*=\s*(?:d|r|res|resp)\.{re.escape(resp_key)}\b",
            _JS):
        holders.append((m.group(1), _JS[m.end():m.end() + 2500]))
    for m in re.finditer(
            rf"(\w+)\s*=\s*(?:\w+\s*\.\s*concat\s*\(\s*)?listOf\(\s*"
            rf"(?:d|r|res|resp|ov)\s*,\s*['\"]{re.escape(resp_key)}['\"]\s*\)",
            _JS):
        holder = m.group(1)
        # Отрисовка после перехода на страницы часто стоит в ДРУГОЙ функции
        # (`IH_REC = listOf(d,'recovery')` в загрузчике, `.map` в `_ihRender`),
        # поэтому держателя-ГЛОБАЛ ищем по всему слою. Для локальной
        # переменной так делать нельзя: имена вроде `entries` встречаются на
        # разных экранах, и разбор связал бы ключ одного ответа с отрисовкой
        # другого — проверено, выходит восемь ложных находок подряд.
        glob = bool(re.fullmatch(r"[A-Z][A-Z0-9_]*", holder))
        holders.append((holder, _JS if glob else _JS[m.end():m.end() + 2500]))
    for holder, tail in holders:
        mm = re.search(rf"\b{re.escape(holder)}\.map\(\s*(\w+)\s*=>", tail)
        if not mm:
            continue
        var = mm.group(1)
        body = _callback_body(tail, mm.end())
        for f in re.finditer(rf"\b{re.escape(var)}\.(\w+)\b", body):
            found.add((f.group(1), body[:160]))
    return found


def _mismatches() -> list[str]:
    bad: list[str] = []
    for resp_key, item_keys in _response_item_shapes().items():
        for field, frag in _fields_read_on(resp_key):
            if field in item_keys or (resp_key, field) in _ALLOWED:
                continue
            bad.append(
                f"{resp_key}[].{field} — бэкенд кладёт {sorted(item_keys)}; "
                f"фрагмент: {' '.join(frag.split())[:110]}"
            )
    return bad


# ── Сам гейт ───────────────────────────────────────────────────────────────

def test_frontend_reads_only_item_fields_backend_puts_there():
    bad = _mismatches()
    assert not bad, (
        "фронт читает поля элементов списка, которых в ответе нет — строка "
        "молча отрисуется пустой:\n  " + "\n  ".join(sorted(bad))
    )


def test_the_gate_actually_compares_something():
    """Если разбор перестанет находить пары, гейт станет зелёным навсегда.

    Порог низкий осознанно: однозначных (без омонимов) списочных ключей всего 32
    — это цена точности, а не слабость разбора. Числа ниже — замер, а не
    пожелание: 32 ключа и 17 сопоставленных пар. Упало — значит разбор ответа
    или JS сломался, и гейт зеленеет ни на чём.

    12.11.2026: 15 -> 14. Модуль «Инфраструктура» перевёл журнал аудита и пулы
    на ответ `{rows, total}` (листание с итогом), а `rows` — омоним у десятков
    ручек и в сопоставление не идёт. Пропали пары audit и pools, добавилась
    held; разбор при этом исправен (проверено сравнением выдачи до и после).

    25.11.2026: 14 -> 13. Экран расписания бота разделён на загрузчик и
    отрисовку (`loadSchedules` -> `schRender`) ради догрузки страниц, а пара
    ищется там, где ключ ответа и чтение полей стоят в ОДНОЙ функции. Пропала
    пара schedules; остальные тринадцать те же, что были (сверено перебором
    выдачи до и после правки). Разбор исправен — изменилась форма экрана.

    30.11.2026: 13 -> 12. Журнал самопочинок на экране «Здоровье» получил
    страницы, и чтение ответа переехало с `d.recovery` на общую дверь
    `listOf(d,'recovery')` — литерального обращения к полю ответа в функции
    больше нет, а пара ищется именно по нему. Пропала пара recovery;
    остальные двенадцать те же (сверено перебором выдачи на базе круга
    18174be6 и после правок: 37 списочных ответов в обоих случаях). То есть
    снова изменилась форма ЭКРАНА, а не сломался разбор.

    30.11.2026, позже: порог ОСТАЛСЯ 12, но уже не по той причине. Этот
    докстринг обещал, что когда переходов на `listOf` станет много, пару надо
    будет искать по ВТОРОМУ АРГУМЕНТУ двери, — так и сделано: разбор читает
    `listOf(d,'ключ')`, и за глобалом-держателем (`IH_REC = listOf(d,…)`,
    отрисовка в другой функции) идёт по всему слою. Два списка этого круга
    (пересечения аудиторий и сводка РОЯ) вернулись в сопоставление, и ещё
    один переход на страницы порога уже не снизит.

    Ловушка этого шага, проверенная на себе: за ЛОКАЛЬНОЙ переменной по всему
    слою идти нельзя. Имена вроде `entries` встречаются на разных экранах, и
    первая версия связала ключ одного ответа с отрисовкой другого — восемь
    ложных находок подряд, из них ни одной настоящей. По всему слою ищется
    только держатель-глобал (`[A-Z][A-Z0-9_]*`), у локальной — прежние 2500
    символов после присваивания."""
    shapes = _response_item_shapes()
    assert len(shapes) >= 28, f"разобрано лишь {len(shapes)} списочных ответов"
    compared = sum(1 for k in shapes if _fields_read_on(k))
    assert compared >= 12, f"сопоставлено лишь {compared} пар — разбор JS сломался"


# ── Проверка самого измерителя ─────────────────────────────────────────────

def test_gate_catches_a_synthetic_mismatch():
    """Зелёный гейт, который не умеет краснеть, не защищает ничего."""
    api = '''
def h(request):
    return _json_resp({"widgets": [{"name": r["n"], "count": r["c"]} for r in rows]})
'''
    tree = ast.parse(api)
    keys = None
    for n in ast.walk(tree):
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                and n.func.id == "_json_resp"):
            keys = _literal_item_keys(n.args[0].values[0])
    assert keys == {"name", "count"}
    js = "txt('x', d.widgets.map(w=>`${w.name}: ${w.total}`).join(''));"
    m = re.search(r"d\.widgets\s*\.map\(\s*(\w+)\s*=>", js)
    body = _callback_body(js, m.end())
    read = {f.group(1) for f in re.finditer(r"\bw\.(\w+)\b", body)}
    assert read == {"name", "total"}
    assert read - keys == {"total"}, "несовпадение поля должно быть видно"


def test_callback_body_stops_at_the_end_of_the_map():
    """Именно на этом ломалось окно фиксированной длины."""
    js = "xs.map(v=>`${v.a}`).join('') ; later.forEach(v=>v.b)"
    m = re.search(r"xs\.map\(\s*(\w+)\s*=>", js)
    body = _callback_body(js, m.end())
    assert "v.a" in body and "v.b" not in body


# ── Прежняя поломка закрыта именно так, как ожидается ──────────────────────

def _ad_intel_render() -> str:
    """Тело loadAdIntel — по балансу скобок от его открывающей, а не окном."""
    i = _JS.find("/api/miniapp/ad_intel")
    assert i != -1, "экран «Разведка рекламы» не найден"
    j = _JS.rfind("async function", 0, i)
    k = _JS.find("{", _JS.find("(", j))
    return _callback_body(_JS, k + 1)


def _ad_intel_shapes() -> dict[str, set[str]]:
    """Форма ответа именно `ad_intel_overview`.

    Через общий разбор её не достать: `top_channels` — омоним (тот же ключ
    отдаёт другой эндпоинт, и динамически), поэтому из сопоставимых он
    исключён. Это цена точности общего гейта, а не повод оставить экран без
    проверки — берём хендлер поимённо.
    """
    tree = ast.parse(_API_SRC)
    for fn in ast.walk(tree):
        if not (isinstance(fn, (ast.AsyncFunctionDef, ast.FunctionDef))
                and fn.name == "ad_intel_overview"):
            continue
        out: dict[str, set[str]] = {}
        for n in ast.walk(fn):
            if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                    and n.func.id == "_json_resp"):
                continue
            for k, v in zip(n.args[0].keys, n.args[0].values):
                if isinstance(k, ast.Constant) and isinstance(k.value, str):
                    keys = _literal_item_keys(v)
                    if keys:
                        out[k.value] = keys
        return out
    raise AssertionError("ad_intel_overview не найден")


def test_ad_intel_rows_use_the_real_contract():
    """Из пяти полей совпадало одно; проверяем поимённо, чтобы возврат к
    выдуманным именам не прошёл незамеченным."""
    shapes = _ad_intel_shapes()
    assert {"username", "subscribers", "er_rate", "quality_score"} <= shapes["top_channels"]
    assert {"username", "placements", "last_seen"} <= shapes["top_advertisers"]
    render = _ad_intel_render()
    for dead in ("channel_username", "placements_count", "avg_er",
                 "advertiser_name", "total_placements", "avg_spend"):
        assert dead not in render, (
            f"экран «Разведка рекламы» снова читает несуществующее поле {dead}"
        )


def test_gate_derives_item_fields_from_the_select_list():
    """Вывод формы из запроса — и там, где имя колонки задаёт Postgres, молчок.

    Вторая половина важнее первой. Выражение без псевдонима (`COUNT(*)`,
    `a || b`) имя получает по правилам Postgres, и угадывать его за него —
    прямой путь обвинить фронт в чужом имени. Такой запрос мерка не разбирает
    вовсе: лучше не сравнить, чем соврать.
    """
    def keys_of(src: str):
        fn = ast.parse(src).body[0]
        for n in ast.walk(fn):
            if (isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                    and n.func.id == "_json_resp"):
                return _sql_item_keys(fn, n.args[0].values[0])
        raise AssertionError("ответ не найден в примере")

    plain = """
async def h(request):
    rows = await pool.fetch("SELECT id, tg_thread_id, t.topic_name FROM x WHERE a=$1")
    return _json_resp({"threads": [dict(r) for r in rows]})
"""
    assert keys_of(plain) == {"id", "tg_thread_id", "topic_name"}

    spread = """
async def h(request):
    rows = await pool.fetch("SELECT id, created_at AS made FROM x")
    return _json_resp({"threads": [{**dict(r), "when": r["created_at"]} for r in rows]})
"""
    assert keys_of(spread) == {"id", "made", "when"}

    for silent, why in (
        ("""
async def h(request):
    rows = await pool.fetch("SELECT * FROM x")
    return _json_resp({"threads": [dict(r) for r in rows]})
""", "SELECT * — форму задаёт таблица"),
        ("""
async def h(request):
    rows = await pool.fetch("SELECT COUNT(*), id FROM x GROUP BY id")
    return _json_resp({"threads": [dict(r) for r in rows]})
""", "выражение без псевдонима — имя за Postgres"),
        ("""
async def h(request):
    rows = await pool.fetch(f"SELECT {cols} FROM x")
    return _json_resp({"threads": [dict(r) for r in rows]})
""", "подстановка вместо списка выборки"),
    ):
        assert keys_of(silent) is None, f"мерка разобрала то, что не должна: {why}"


def test_gate_derives_fields_when_rows_go_out_as_a_variable():
    """`{"items": rows}` — не динамика: список выборки лежит рядом.

    И дважды проверяется молчание. Поле, ДОПИСАННОЕ после запроса, обязано
    попасть в множество (иначе честный `sent_at` выглядел бы чтением
    несуществующего), а переменная, которой присваивают дважды, формы не
    задаёт вовсе.
    """
    def keys_of(src: str):
        fn = ast.parse(src).body[0]
        for n in ast.walk(fn):
            if (isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                    and n.func.id == "_json_resp"):
                return _rows_var_keys(fn, n.args[0].values[0])
        raise AssertionError("ответ не найден в примере")

    plain = """
async def h(request):
    rows = await _safe_fetch(pool, "SELECT l.tg_user_id, status FROM dm_campaign_log")
    return _json_resp({"items": rows})
"""
    assert keys_of(plain) == {"tg_user_id", "status"}

    written = """
async def h(request):
    rows = await _safe_fetch(pool, "SELECT tg_user_id, sent_at FROM dm_campaign_log")
    for r in rows:
        r["sent_at"] = r["sent_at"].isoformat()
        r["name"] = "кто-то"
    return _json_resp({"items": rows})
"""
    assert keys_of(written) == {"tg_user_id", "sent_at", "name"}

    twice = """
async def h(request):
    rows = await _safe_fetch(pool, "SELECT tg_user_id FROM dm_campaign_log")
    if flag:
        rows = await _safe_fetch(pool, "SELECT status FROM dm_campaign_log")
    return _json_resp({"items": rows})
"""
    assert keys_of(twice) is None, "две разные выборки — форма не выводится"

    computed = """
async def h(request):
    rows = await _safe_fetch(pool, "SELECT tg_user_id FROM dm_campaign_log")
    for r in rows:
        r[name] = 1
    return _json_resp({"items": rows})
"""
    assert keys_of(computed) is None, "ключ с невычислимым именем — форма не выводится"
