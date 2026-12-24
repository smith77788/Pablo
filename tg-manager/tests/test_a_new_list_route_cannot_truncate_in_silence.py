"""Новая ручка-список не может молча обрезать выдачу. Храповик.

РАЗРЫВ. За две итерации десяток списков переведён на страницы с честным
итогом (`_list_limit` + `_page_meta`), но ничто не мешает завести одиннадцатый
с жёстким `LIMIT 50` в тексте запроса. Именно так и появились все найденные:
никто не выбирал «обрезать молча» — потолок ставился как «чтобы не тащить всё»,
и экран потом выдавал кусок за целое («Посты (50)», «Всего планов 200» над
пятьюдесятью строками).

ПОЧЕМУ СЧЁТ, А НЕ СПИСОК ИМЁН. Реестр имён руками ловит только то, что кто-то
вспомнил в него дописать — в этом проекте так дважды проходили мимо проверки
целые пути (`auto_merge_with_confidence`, реестр дверей идемпотентности).
Здесь храповик: число молчаливых потолков в слое мини-аппа может только
уменьшаться. Новый — красный, и красным становится у того, кто его завёл.

Потолок остаётся законным там, где он не про список владельца: `LIMIT 1`,
`LIMIT 10` под «частые причины», выборки под сводку. Поэтому считаются только
потолки от двадцати: меньше — это про виджет, больше — почти всегда про
список, который человек листает.
"""
from __future__ import annotations

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]

# Столько молчаливых потолков от 20 осталось на 29.11.2026 (было 75 на
# 25.11.2026; восемь закрыты страницами в этот день: посты вирт.админа,
# история клонирований, заказы продвижения, склад ботов, история позиций и
# разбивка отчёта ЛС). Число может только убывать: перевели список на
# страницы — уменьшите его тем же коммитом.
#
# 06.12.2026: 67 -> 66. Храповик был КРАСНЫМ на рабочей ветке (68 против 67):
# новый потолок завели, число не уменьшили. Закрыт список приостановок
# предохранителя (`mini_app_protection.immunity_state`): он отдавал
# `paused_total = len(rows)`, то есть итог, равный длине куска, и пятьдесят
# приостановок выдавались за все. Приостановка держит ТИП ОПЕРАЦИЙ — невидимая
# строка означает операцию, которая не поедет, и владелец не узнает почему.
# 06.12.2026, вторая правка: 66 -> 55, и ни одного потолка при этом не
# закрыли — правился ИЗМЕРИТЕЛЬ. Он считал находкой (а) ручку с конвертом
# страницы, собранным руками (свой COUNT(*) и `has_more` рядом — тот же
# контракт, что `_page_meta`), и (б) потолок, упомянутый в КОММЕНТАРИИ, то
# есть разбор уже закрытой находки. Из под шестидесяти имён больше десятой
# части были здоровы; храповик, который краснеет не по делу, перестают
# читать — а это ровно тот сторож, который должен ловить новый потолок у
# того, кто его завёл. И (в) потолок, упомянутый в ДОКСТРИНГЕ — то есть в
# разборе находки, которой этот же докстринг и посвящён.
# 06.12.2026, круг 17: 55 -> 49. Шесть потолков закрыла рабочая ветка
# (чужие правки, влитые в канон), а храповик об этом не знал и краснел на
# «планку пора опустить» — то есть переставал ловить новые.
# 06.12.2026, круг 17: 49 -> 44. Закрыты пять настоящих потолков: лента
# получателей и разбивка по аккаунтам в карточке кампании ЛС, правила
# кросспостинга, сохранённые получатели подарков, подписчики бота. У каждого
# теперь `_list_limit` + честный COUNT(*) + `_page_meta`, а экран говорит
# «показано N из M» и даёт «показать ещё».
# И 44 -> 43: список пользователей платформы (админский экран) тоже стал
# страницей с итогом, и к нему добавился поиск на сервере.
# 07.12.2026, круг 21: 39 -> 37, и снова правился ИЗМЕРИТЕЛЬ, а не код. Поиск
# по своим ботам (`find.find_owned_bots`) и ещё одно место собирают конверт
# страницы запросом: CTE `matches`, из него `page` с `OFFSET $n`, рядом
# `tally` с `count(*)`, итог уходит колонкой `total`. Слова `has_more` в этой
# форме нет, и детектор считал её молчаливым потолком. Пробник ниже.
# 07.12.2026, круг 21: 43 -> 39. Закрыты четыре настоящих потолка: журнал
# кампании «Радар ниши», журнал прогрева аккаунта, журнал ходов разогрева
# чата и список кампаний ЛС. У каждого теперь `_list_limit` + честный
# COUNT(*) + `_page_meta`, экран просит offset и рисует «показать ещё». У
# кампаний ЛС заодно починены плитки: «Запущено»/«Завершено» считались по
# загруженной пятидесятке, теперь считает сервер по всей выборке.
# 07.12.2026: 44 -> 43 без закрытия ни одного потолка — снова правился
# ИЗМЕРИТЕЛЬ. Карточка канала завела CTE-окно `LIMIT 512` под внешним
# `LIMIT 8`: наружу уходит восемь строк, то есть виджет, а детектор считал
# внутреннее окно молчаливым потолком. Пробники на обе стороны стоят ниже.
# 17.12.2026: правился ИЗМЕРИТЕЛЬ, число не менялось. Подсчёт целей в
# выгрузке операций ставит `LIMIT 101`/`LIMIT 2001` и тут же проверяет
# `count(*) <= 100`/`<= 2000`: это замер бюджета, превышение уходит экрану
# отдельным состоянием (`operation_limit`/`receipt_limit`). Пробники на обе
# стороны стоят ниже.
BASELINE = 37

_LIMIT = re.compile(r"\bLIMIT\s+(\d+)")


def _docstring_lines(src: str) -> set[int]:
    """Номера строк (с единицы), занятых ДОКСТРИНГАМИ.

    Та же беда, что с комментариями, и она же дороже: докстринги здесь
    разбирают закрытые находки дословно («Было `LIMIT 50` без слова об
    остальных»), и детектор считал такой разбор новым потолком — прямо в
    ручке, которую этим разбором и починили (`growth.experiments_list`).
    Строки с SQL не затрагиваются: берутся только докстринги, то есть первый
    оператор модуля, класса или функции.
    """
    import ast

    out: set[int] = set()
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return out
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Module, ast.ClassDef,
                                 ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        body = getattr(node, "body", None) or []
        if not body:
            continue
        first = body[0]
        if (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)):
            out.update(range(first.lineno, (first.end_lineno or first.lineno) + 1))
    return out


def _query_text(lines: list[str], i: int) -> str:
    """Текст ТОГО ЖЕ запроса, в строке которого найден потолок.

    Границы — тройные кавычки: окно ±40/25 строк захватывает соседние запросы,
    и их OFFSET о нашем не говорит ничего.
    """
    start = i
    while start > 0 and '"""' not in lines[start]:
        start -= 1
    end = i
    while end < len(lines) - 1 and '"""' not in lines[end + 1]:
        end += 1
    return "\n".join(lines[start:end + 2])


def _query_pages_itself(lines: list[str], i: int, window: str) -> bool:
    """Запрос сам считает итог и сам берёт страницу.

    Такой формой написан поиск по своим ботам: CTE `matches`, из него `page`
    с `OFFSET $5` и `tally` с `count(*)`, итог уходит на экран колонкой
    `total`. Конверт собран руками и без слова `has_more`, но контракт тот же,
    а детектор считал это молчаливым потолком.
    """
    q = _query_text(lines, i)
    if not re.search(r"OFFSET\s*\$", q, re.I):
        return False
    return bool(re.search(r"count\(\*\)", q, re.I)
                or re.search(r"COUNT\(\*\)|_safe_count\(", window))


def _is_overflow_probe(lines: list[str], i: int, cap: int) -> bool:
    """Потолок N+1, за которым тот же запрос проверяет `count(*) <= N`.

    Это не обрезка списка, а замер бюджета: запрос дочитывает ровно одну
    строку сверх допуска, чтобы ЗНАТЬ, что допуск превышен, и сказать об этом
    экрану отдельной колонкой (так устроен подсчёт целей в выгрузке операций:
    `LIMIT 101` и `count(*) <= 100` → состояние `operation_limit`). Число
    должно совпасть ровно: `LIMIT 101` при `count(*) <= 50` — по-прежнему
    находка.
    """
    q = _query_text(lines, i)
    return any(int(n) == cap - 1
               for n in re.findall(r"count\(\*\)\s*<=\s*(\d+)", q, re.I))


def _outer_cap_is_small(lines: list[str], i: int) -> bool:
    """Закрывается ли ЭТОТ ЖЕ запрос потолком меньше двадцати.

    Смотрим вперёд до конца строкового литерала запроса (тройная кавычка) —
    дальше идёт уже другой запрос, и его потолок об этом ничего не говорит.
    """
    for line in lines[i + 1:i + 40]:
        m = _LIMIT.search(line)
        if m and int(m.group(1)) < 20:
            return True
        if '"""' in line:
            break
    return False


def _scan(lines: list[str], label: str, skip: set[int] | None = None) -> list[str]:
    """Один разбор на всех: и по файлам, и по пробникам.

    Два экземпляра этой логики (один для кода, один для пробников) означали бы,
    что пробник подтверждает не тот детектор, который работает.
    """
    out = []
    skip = skip or set()
    for i, line in enumerate(lines):
        if i + 1 in skip:
            continue
        m = _LIMIT.search(line)
        if not m or int(m.group(1)) < 20:
            continue
        # Потолок, упомянутый в КОММЕНТАРИИ, — не потолок. В этом слое
        # комментарии разбирают прошлые находки дословно («раньше запрос был
        # жёстко LIMIT 30»), и каждый такой разбор детектор считал новой
        # находкой: объяснение закрытого бага работало против того, кто его
        # написал.
        hash_at = line.find("#")
        if hash_at != -1 and hash_at < m.start():
            continue
        # Окно ±40/25 строк — это тело ручки.
        window = "\n".join(lines[max(0, i - 40):i + 25])
        if "_page_meta(" in window:
            continue
        # Конверт страницы бывает и собранным руками: отдельный COUNT(*) по
        # тому же условию и `has_more` рядом — ТОТ ЖЕ контракт, и экран по нему
        # честен. Пока такие места считались находками, детектор держал под
        # шестьдесят имён, из которых часть была здорова, — а храповик, который
        # краснеет не по делу, перестают читать.
        if "has_more" in window and re.search(r"COUNT\(\*\)|_safe_count\(", window):
            continue
        # Потолок ВНУТРЕННЕГО окна, за которым в том же запросе стоит маленький
        # внешний потолок, списка не обрезает: наружу уходит ровно столько, сколько
        # разрешил внешний LIMIT, то есть виджет. Так устроена карточка канала:
        # CTE берёт последние 512 операций владельца, а отдаётся из них не больше
        # восьми (`LIMIT 8`). Считать это молчаливым потолком — ложная находка, а
        # храповик с ложной находкой перестают читать (CLAUDE.md).
        if _outer_cap_is_small(lines, i):
            continue
        if _query_pages_itself(lines, i, window):
            continue
        if _is_overflow_probe(lines, i, int(m.group(1))):
            continue
        out.append(f"{label}:{i + 1} LIMIT {m.group(1)}")
    return out


def _silent_ceilings() -> list[str]:
    out = []
    for path in sorted((ROOT / "services").glob("mini_app*.py")):
        src = path.read_text(encoding="utf-8")
        out += _scan(src.split("\n"), path.name, _docstring_lines(src))
    return out


def _probe(src: str) -> list[str]:
    return _scan(src.split("\n"), "probe", _docstring_lines(src))


def test_the_number_of_silent_ceilings_only_goes_down():
    found = _silent_ceilings()
    assert len(found) <= BASELINE, (
        "появился новый молчаливый потолок в списке мини-аппа: выдача обрежется, "
        "а экран выдаст кусок за целое. Поставьте _list_limit/_list_offset и "
        "_page_meta, либо, если это не список владельца, оставьте LIMIT меньше "
        "двадцати.\n" + "\n".join(found[-12:]))


def test_the_baseline_is_not_stale():
    """Опустили потолков больше, чем записано — обновите число, иначе храповик встал."""
    found = _silent_ceilings()
    assert len(found) >= BASELINE - 5, (
        f"молчаливых потолков осталось {len(found)}, а храповик держит {BASELINE}: "
        "запишите новое число, иначе он перестанет ловить новые")


def test_the_measurer_sees_a_known_unhealthy_case():
    """Пробник на заведомо больном примере: детектор без него доверия не стоит."""
    src = "\n".join([
        "    async def bad_list(request):",
        '        rows = await pool.fetch("SELECT * FROM t WHERE owner_id=$1 LIMIT 50", uid)',
        '        return _json_resp({"items": rows})',
    ])
    assert _probe(src), (
        "детектор не видит заведомо больной пример — чинить надо его, а не "
        "код. Раньше этот пробник проверял сам себя (регулярка по своему же "
        "тексту), то есть не проверял детектор вовсе.")


def test_the_measurer_does_not_flag_a_hand_built_page():
    """Конверт страницы, собранный руками, — тот же контракт, не находка."""
    src = "\n".join([
        "    async def good_list(request):",
        '        rows = await _safe_fetch(pool, "SELECT * FROM t LIMIT 500", uid)',
        '        total = await _safe_count(pool, "SELECT COUNT(*) FROM t", uid)',
        '        return _json_resp({"items": rows, "total": total,',
        '                           "page": {"has_more": len(rows) < total}})',
    ])
    assert not _probe(src), "честная ручка со своим итогом считается находкой"


def test_the_measurer_does_not_flag_an_overflow_probe():
    """Замер бюджета N+1 с явной проверкой `<= N` — не молчаливый потолок."""
    src = "\n".join([
        "    async def export(request):",
        '        rows = await pool.fetch("""',
        "            WITH probe AS (SELECT id FROM t LIMIT 101),",
        "            budget AS (SELECT count(*) <= 100 AS allowed FROM probe)",
        "            SELECT * FROM probe CROSS JOIN budget",
        '        """, uid)',
    ])
    assert not _probe(src), "замер бюджета N+1 считается находкой"


def test_the_measurer_still_flags_a_probe_with_the_wrong_number():
    """`LIMIT 101` при проверке `<= 50` — не замер, а обрезка."""
    src = "\n".join([
        "    async def export(request):",
        '        rows = await pool.fetch("""',
        "            WITH probe AS (SELECT id FROM t LIMIT 101),",
        "            budget AS (SELECT count(*) <= 50 AS allowed FROM probe)",
        "            SELECT * FROM probe CROSS JOIN budget",
        '        """, uid)',
    ])
    assert _probe(src), "детектор пропустил обрезку, притворившуюся замером"


def test_the_measurer_does_not_flag_a_docstring():
    """Разбор закрытой находки в докстринге ручки — не находка в ней же."""
    src = "\n".join([
        "async def good_list(request):",
        '    """Эксперименты страницами.',
        "",
        "    Было `LIMIT 50` без слова об остальных.",
        '    """',
        "    limit = _list_limit(request, 50, 500)",
    ])
    assert not _probe(src), "докстринг про прошлый потолок считается потолком"


def test_the_measurer_does_not_flag_a_comment():
    """Разбор закрытой находки в комментарии — не новая находка."""
    src = "\n".join([
        "    async def good_list(request):",
        "        # Раньше запрос был жёстко LIMIT 30 без offset и без итога.",
        "        limit = _list_limit(request, 30, 200)",
    ])
    assert not _probe(src), "комментарий про прошлый потолок считается потолком"


def test_the_measurer_still_sees_a_ceiling_next_to_an_unrelated_count():
    """И не глохнет: `has_more` рядом сам по себе находку не закрывает."""
    src = "\n".join([
        "    async def bad_list(request):",
        '        rows = await pool.fetch("SELECT * FROM t WHERE owner_id=$1 LIMIT 50", uid)',
        '        return _json_resp({"items": rows, "page": {"has_more": False}})',
    ])
    assert _probe(src), (
        "детектор перестал видеть молчаливый потолок: одного слова has_more "
        "без своего COUNT(*) для тишины достаточно быть не должно")


def test_the_measurer_does_not_flag_a_paged_route():
    """И на заведомо здоровом: ручка со страницей не считается находкой."""
    src = "\n".join([
        "    async def good_list(request):",
        "        limit = _list_limit(request, 20, 200)",
        '        rows = await pool.fetch("SELECT * FROM t LIMIT $2 OFFSET $3", uid, limit, 0)',
        '        return _json_resp({"items": rows, "page": _page_meta(0, limit, len(rows), 7)})',
    ])
    assert not _probe(src), "ручка со страницей считается находкой"


def test_the_detector_ignores_an_inner_window_closed_by_a_small_limit():
    """Пробник: CTE-окно под маленьким внешним потолком — не находка."""
    good = '''
    rows = await pool.fetch(
        """WITH recent AS MATERIALIZED (
               SELECT id FROM operation_queue WHERE owner_id=$1
               ORDER BY id DESC LIMIT 512
           )
           SELECT id FROM recent WHERE ok ORDER BY id DESC LIMIT 8""", uid)
'''
    assert _probe(good) == [], (
        "внутреннее окно под внешним LIMIT 8 наружу ничего не обрезает")


def test_the_detector_still_sees_a_plain_ceiling_after_the_relaxation():
    """Обратный пробник: послабление не должно глушить обычный потолок."""
    bad = '''
    rows = await pool.fetch(
        """SELECT id FROM posts WHERE owner_id=$1 ORDER BY id DESC LIMIT 50""", uid)
    return _json_resp({"items": [dict(r) for r in rows]})
'''
    assert len(_probe(bad)) == 1, "обычный молчаливый потолок перестал находиться"


def test_the_detector_ignores_a_query_that_pages_and_counts_itself():
    """Пробник: CTE со своим count(*) и OFFSET — не молчаливый потолок."""
    good = '''
    row = await pool.fetchrow(
        """WITH matches AS (SELECT * FROM bots WHERE added_by=$1),
                page AS (SELECT * FROM matches ORDER BY bot_id LIMIT 30 OFFSET $2),
                tally AS (SELECT count(*) AS total FROM matches)
           SELECT page.*, total FROM tally LEFT JOIN page ON true""", uid, off)
'''
    assert _probe(good) == [], "запрос сам считает итог и сам листает"
