"""Ленивая загрузка кода мини-аппа (services/miniapp_lazy.py).

Первое открытие тянуло ~510 КБ brotli, из них ~420 КБ — код разделов, которые
на старте не вызываются. Сервер режет страницу: функции, на которые нет
ничего, кроме прямых вызовов, уходят в куски `lazy/<хэш>.js`, на их место
встают синхронные подгрузчики.

Здесь проверяется:
* лексер и поиск верхнеуровневых функций — на ловушках и на настоящем
  мини-аппе против дерева TypeScript (набор имён совпадает один в один);
* правила безопасности: ссылка-значение, `window.имя = …`, `new имя`,
  `имя.свойство`, дубль, имя переменной, `window[k] = …` — функция остаётся
  на месте (или страница не режется вовсе);
* остаток страницы и каждый кусок разбираются без ошибок, а вместе они
  содержат ровно те функции, что были;
* сервер: первая отдача — полная страница и нарезка в фоне; дальше —
  ленивая с загрузчиком; кусок по хэшу кэшируется навсегда; `?full=1` и
  MINIAPP_LAZY=0 — полная;
* бюджет первого открытия.

Поведение в браузере (паритет функций и обход всех экранов) —
deploy/scripts/lazy_check.mjs.
"""
from __future__ import annotations

import asyncio
import gzip
import json
import os
import re
import subprocess

import pytest

from services import miniapp_lazy as lz
from services import miniapp_minify as mm
from tests.test_miniapp_minify import _typescript

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = os.path.join(ROOT, "mini_app")


def _names(src: str) -> list[str]:
    return [f.name for f in lz.top_level_functions(lz.tokenize(src))]


def test_finds_only_top_level_declarations():
    src = (
        "'use strict';\n"
        "function a(x, y = 1) { const s = '}function no(){'; return `${ {k: 1}.k }}`; }\n"
        "async function b() { function inner() {} return /}{/.test('x') }\n"
        "function* g() {}\n"
        "const e = function named() {};\n"
        "const f = async function () {};\n"
        "x = 1\nfunction c() { if (a) { return { d: function () {} } } }\n"
        "const r = 4 / 2 / 1; function d() { return r }\n"
        "foo(function cb() {});\n"
    )
    assert _names(src) == ["a", "b", "g", "c", "d"]
    fs = {f.name: f for f in lz.top_level_functions(lz.tokenize(src))}
    assert src[fs["b"].start:fs["b"].end].startswith("async function b()")
    assert fs["a"].length == 1                       # y = 1 — уже не считается
    assert src[fs["c"].start:fs["c"].end].endswith("} } }")


def _split(index_js: str, screens: dict[str, str] | None = None, boot=None) -> lz.Split:
    screens = screens or {}
    html = ("<html><head><script>/*мелкий*/</script></head><body>"
            "<button onclick=\"fromHtml(1)\">x</button>"
            f"<script>{index_js}</script>"
            + "".join(f'<script src="{k}"></script>' for k in screens)
            + "</body></html>")
    return lz.split_page(html, screens.get, lambda t, _l: t, boot=boot, min_inline=0)


def _lazy(sp: lz.Split) -> set[str]:
    return {n for c in sp.chunks for n in c.names}


def test_only_call_only_functions_go_lazy():
    js = (
        "'use strict';\n"
        "function called() { return 1 }\n"
        "function fromHtml(n) { return n }\n"
        "function asValue() {}\n"
        "function wrapped() {}\n"
        "function withProp() {}\n"
        "function ctor() {}\n"
        "function twice() {}\n"
        "function shadowed() {}\n"
        "function viaWindow() {}\n"
        "function inString() {}\n"
        "function guarded() {}\n"
        "const v = called() + (typeof guarded === 'function' ? 1 : 0);\n"
        "setTimeout(asValue, 1);\n"
        "window.wrapped = function () {};\n"
        "withProp.cache = {};\n"
        "new ctor();\n"
        "let shadowed2 = 1;\n"
        "window.viaWindow();\n"
        "el.innerHTML = '<b onclick=\"inString.x()\">';\n"
    )
    sp = _split(js, {"screens/a.js": "function twice() {}\nvar shadowed = 2;\n"})
    lazy = _lazy(sp)
    assert {"called", "fromHtml", "guarded", "viaWindow"} <= lazy
    for nm in ("asValue", "wrapped", "withProp", "ctor", "twice", "shadowed", "inString"):
        assert nm not in lazy, nm
        assert nm in sp.kept, nm


def test_boot_functions_stay_in_the_page():
    sp = _split("function hot() {}\nfunction cold() {}\nhot();\n", boot={"hot"})
    assert _lazy(sp) == {"cold"}
    assert "function hot()" in sp.html and "function cold()" not in sp.html


def test_dynamic_window_assignment_refuses_the_split():
    with pytest.raises(ValueError):
        _split("function a() {}\nwindow[k] = function () {};\n")
    with pytest.raises(ValueError):
        _split("function a() {}\nObject.assign(window, {a: 1});\n")
    # Чтение и вызов по имени — можно: так плитки и сервер зовут разделы.
    sp = _split("function a() {}\nif (typeof window[k] === 'function') window[k]();\n")
    assert _lazy(sp) == {"a"}


def test_strict_mode_follows_the_source():
    sp = _split("'use strict';\nfunction s() {}\n",
                {"screens/x.js": "function loose() { return this }\n"})
    by = {c.names[0]: c for c in sp.chunks}
    assert by["s"].strict and by["s"].body.startswith('"use strict";')
    assert not by["loose"].strict and not by["loose"].body.startswith('"use strict"')


def test_loader_comes_before_every_cut_script_and_screen_residue_is_inline():
    sp = _split("function a() {}\n", {"screens/x.js": "function b() {}\nconst k = 1;\n"})
    i = sp.html.index("__lazyLoadAll")
    assert i < sp.html.index("const k = 1")
    assert 'src="screens/x.js"' not in sp.html


def test_markup_containers_become_empty_shells():
    filler = "<p>" + "x" * 300 + "</p>"
    html = ("<body><div id=\"app\">"
            f"<div class=\"screen show\" id=\"s-start\">{filler}</div>"
            f"<div class=\"screen\" id=\"s-home\">{filler}</div>"
            f"<div class=\"screen\" id=\"s-a\"><div><input id=\"aIn\" class=\"fld\"></div>{filler}"
            f"<div class=\"mbg\" id=\"inner-modal\">{filler}</div></div>"
            f"<div class=\"mbg\" id=\"m-b\"><span data-key=\"k1\">{filler}</span></div>"
            f"<div class=\"screen\" id=\"s-script\"><script>var q = '<div>';</script>{filler}</div>"
            "<div class=\"screen\" id=\"s-tiny\"><b>1</b></div>"
            "</div></body>")
    page, inner, ids, words = lz.defer_markup(html, {"s-home"})
    assert set(inner) == {"s-a", "m-b"}          # показанный, оставленный, со скриптом, пустой — на месте
    assert '<div class="screen" id="s-a" data-lz="1"></div>' in page
    assert '<div class="mbg" id="m-b" data-lz="1"></div>' in page
    assert "inner-modal" in inner["s-a"] and "inner-modal" not in page
    assert ids["s-a"] == ["aIn", "inner-modal"]
    assert {"input", "fld", "span", "data-key", "k1", "p"} <= words
    assert "screen" not in words                 # класс каркаса остаётся в странице
    # Вынули и вставили назад — та же страница.
    back = page
    for cid, part in inner.items():
        back = back.replace(f'id="{cid}" data-lz="1">', f'id="{cid}">' + part, 1)
    assert back == html


def test_markup_chunk_is_a_script_that_registers_html():
    sp = _split("function a() {}\n")
    filler = "<i>" + "y" * 300 + "</i>"
    html = (f"<body><div class=\"screen\" id=\"s-x\">{filler}</div>"
            "<script>function a() {}\nfunction b() {}\nb();\n</script></body>")
    sp = lz.split_page(html, lambda _r: None, lambda t, _l: t, min_inline=0)
    assert sp.deferred == 1 and len(sp.markup) == 1
    body = sp.markup[0].body
    assert body.startswith("__lzHtml(") and body.endswith(");")
    assert json.loads(body[len("__lzHtml("):-2])["s-x"] == filler
    assert sp.html.index('data-lz="1"') < sp.html.index("__lzHtml")   # загрузчик — после разметки


# ── Настоящий мини-апп ────────────────────────────────────────────────────

def _read(rel):
    p = os.path.join(APP, rel)
    return open(p, encoding="utf-8").read() if os.path.exists(p) else None


@pytest.fixture(scope="module")
def real():
    html = mm.minify_html(open(os.path.join(APP, "index.html"), encoding="utf-8").read())
    sp = lz.split_page(html, _read, lambda t, _l: mm.strip_js(t), boot=lz.read_boot(APP))
    return html, sp


def test_real_app_moves_most_code_out(real):
    import brotli  # noqa: F401 — тот же пакет, что у сервера
    html, sp = real
    assert sp.lazy_names > 1500, sp.lazy_names
    # Остались на месте — по причине, и каждая причина из закрытого списка.
    assert all(re.match(r"(ссылка-значение|в строке|нужна на старте|объявлена дважды|"
                        r"имя занято|new |function )", w) for w in sp.kept.values()), sp.kept


_TS = r"""
const ts = require(process.argv[1]);
const fs = require('fs');
const items = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const out = {};
for (const [label, src] of items) {
  const f = ts.createSourceFile('x.js', src, ts.ScriptTarget.Latest, true, ts.ScriptKind.JS);
  out[label] = { errors: f.parseDiagnostics.length,
    funcs: f.statements.filter(s => s.kind === ts.SyntaxKind.FunctionDeclaration && s.name)
      .map(s => s.name.text) };
}
console.log(JSON.stringify(out));
"""


def _ts_run(tmp_path, items):
    ts = _typescript()
    if not ts:
        pytest.skip("нужны node и typescript")
    data = tmp_path / "items.json"
    data.write_text(json.dumps(items), encoding="utf-8")
    proc = subprocess.run(["node", "-e", _TS, ts, str(data)], capture_output=True, text=True,
                          timeout=600)
    assert proc.stdout.strip(), proc.stderr[-800:]
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_function_set_matches_typescript(tmp_path, real):
    """Нарезчик видит ровно те верхнеуровневые функции, что и TypeScript."""
    html, _sp = real
    items = [(f"index#{k}", m.group(1)) for k, m in enumerate(lz._SCRIPT_TAG.finditer(html))]
    for m in lz._SRC_TAG.finditer(html):
        items.append((m.group(1), mm.strip_js(_read(m.group(1)))))
    ts = _ts_run(tmp_path, items)
    for label, src in items:
        assert _names(src) == ts[label]["funcs"], label


def test_residue_and_chunks_parse_and_keep_every_function(tmp_path, real):
    html, sp = real
    items = [(f"page#{k}", m.group(1)) for k, m in enumerate(lz._SCRIPT_TAG.finditer(sp.html))]
    items += [(c.url, c.body) for c in sp.chunks + sp.markup]
    ts = _ts_run(tmp_path, items)
    assert all(v["errors"] == 0 for v in ts.values()), {k: v["errors"] for k, v in ts.items() if v["errors"]}
    before = []
    for k, m in enumerate(lz._SCRIPT_TAG.finditer(html)):
        before += ts_names_of(m.group(1))
    for m in lz._SRC_TAG.finditer(html):
        before += ts_names_of(mm.strip_js(_read(m.group(1))))
    after = [n for v in ts.values() for n in v["funcs"]]
    assert sorted(before) == sorted(after)


def ts_names_of(src):
    return _names(src)


def test_first_open_budget(real):
    """Бюджет первого открытия С ленивой загрузкой: страница, SDK Telegram и
    стили — то, что качается до главного экрана (gzip, как минимум у любого
    клиента). Было 660 КБ (всё сразу), стало ~150 КБ. Код и разметка новых разделов в
    этот бюджет не попадает — он уходит в куски сам; растёт бюджет только от
    разметки и того, что зовёт старт.

    29.11.2026: 170 -> 175 КБ. Круг 3 открыл пять подсистем, построенных на
    сервере и невидимых полностью («Серверы и прокси», «Услуги и поставщики»,
    «Схемы и экземпляры», «Журнал действий», «Диагностика»). Код экранов, как
    и обещано выше, целиком ушёл в ленивые куски, но РАЗМЕТКА остаётся в
    странице: пять заголовков, пять плиток в «Разделах» и поля отбора — это
    замеренные +1,2 КБ (171,9 КБ), и это настоящий рост, а не списанный.
    Разметка у каждого экрана уже минимальна: шапка и один пустой контейнер,
    всё остальное рисует JS из куска.

    30.11.2026, круг 12: 175 -> 176 КБ. Слагаемые замерены по отдельности тем
    же кодом, что ниже: рабочая ветка БЕЗ правок круга — 179 136 байт, то есть
    запас под потолком 179 200 был 64 БАЙТА, и его съели чужие влитые правки.
    Круг добавил 151 байт: каркас окна «Полный разбор объекта» (содержимое
    окна выносится само, остаётся одна строка с id и onclick) и объявления
    глобалов страниц — `SWARM_ROWS`, `RELAYS_ROWS`, `IH_REC`, `OPDET_REPORT`.
    Итог 179 287 байт (175,08 КБ); потолок 176 КБ оставляет около 0,9 КБ.
    К концу круга — 179 397 байт (175,19 КБ): добавились каркас раздела
    «Отклонения» в карточке экосистемы и раздел истории названий канала.

    30.11.2026, круг 13: 176 -> 178 КБ. И главное — ПРЕДПИСАНИЕ ПРОШЛОГО КРУГА
    (абзац ниже, оставлен как было) ОКАЗАЛОСЬ НЕВЕРНЫМ, и это замерено.

    Прошлый круг велел не поднимать потолок, а «убирать разметку из страницы»,
    считая, что шестьдесят каркасов окон стоят по ~100 байт заголовка, то есть
    около четырёх килобайт. Прикидка считала СИМВОЛЫ, а бюджет считается
    ПОСЛЕ gzip. Каркас окна — это шестьдесят почти одинаковых строк
    `<div class="mbg" id="…Mbg" data-lz="1"></div>`: gzip сжимает такое
    повторение почти в ноль, и платим мы только за сами id.

    Проверено делом, а не рассуждением. Каркасы окон вынесены из страницы
    целиком (`defer_markup` отдавал карту «id окна → класс», загрузчик строил
    узел при первом обращении и клал в конец body — окно всё равно наложение,
    место в документе ему не важно). Замер: было 180 563 байта, стало
    180 602 — на 39 байт ХУЖЕ. Карта id в JSON стоит ровно столько же, сколько
    стоили повторяющиеся каркасы, плюс сам код создания узла. Правка
    откачена.

    Так же замерены и остальные пути «убрать разметку», каждый по отдельности:
    экран перехвата ключей — 29 байт, реестр «не приглашать» — 19, раздел
    давления и советов — 12, планировщик намерений — 11, стиль аватаров — 11,
    прогноз инвайта — 7, недельный блок — 4. Два приёма за круг всё же
    применены (каркас «Пульса парка» строится из JS — 91 байт; код стиля
    аватаров вынесен в `screens/presence_avatar.js` — 6 байт), и вместе это
    меньше ста байт при перерасходе в 339.

    ВЫВОД, который стоит помнить: в этом бюджете разметка почти ничего не
    весит, потому что она однообразна и gzip её дедуплицирует. Растёт бюджет
    от РАЗНООБРАЗНОГО — новых id и новых русских слов, то есть от самого факта
    появления новых разделов. Круг 13 открыл двенадцать поверхностей, которых
    в мини-аппе не было (пульс парка, давление, советник, недельный отчёт,
    прогноз запуска, реестр «не приглашать», планировщик намерений, риск бана,
    стиль аватаров и далее), и 819 байт первого открытия — цена именно этого.
    Итог 180 563 байта (176,33 КБ), потолок 178 КБ оставляет 1,7 КБ.

    Поднимать потолок по-прежнему нельзя «с запасом на будущее»: только с
    живым замером и записью, из чего он сложился. А вот требовать «сначала
    убери разметку» больше не нужно — путь измерен и исчерпан.

    Абзац прошлого круга, оставлен как есть (его прикидка опровергнута выше):

    Запас в 64 байта означает, что следующий круг пробьёт этот сторож опять, и
    поднимать потолок в третий раз нельзя — надо убирать разметку из страницы.
    Каркасы окон (`class="mbg" id="…Mbg"`) на странице остаются ВСЕ, даже когда
    содержимое вынесено: их около шестидесяти, по ~100 байт заголовка каждый.
    Следующий шаг — строить каркас окна из JS при первом открытии, тогда и
    заголовок уходит в ленивый кусок.

    02.12.2026, тред «Отполировать интерфейс»: 178 -> 179 КБ. Визуальный слой
    на весь продукт держит часть кода в загрузочном куске: обвязка модернизации
    облика (карты эмодзи→иконка, функции подмены, наблюдатель) зовётся на
    старте, поэтому делитель оставляет её в eager, а не в ленивом. Живой замер:
    канон один — 181 331 байт (177,08 КБ, запас 941 байт), слой поверх него
    +1 617 байт gzip (1 577 обвязка в eager-html, 40 — единый скелет в
    ui_kit.css), итог 182 948 байт (178,66 КБ). Байты искал: таблицы иконок без
    мёртвых строк (54 определения = 54 цели эмодзи), комментарии minify не
    срезает, но они несут документацию.

    02.12.2026, тот же тред, продолжение: 179 -> 180 КБ. Проход по глубоким
    экранам (CRM: вкладки «Сделки»/«Воронка денег», чип «Пора», пустое
    состояние сделок) показал сырые эмодзи 💼/💰/⏰ — их не было в карте
    иконок. Добавил три линейных значка (briefcase/banknote/clock) и их
    сопоставления: тем же кодом чинятся вкладки, кнопка и пустое состояние
    разом. Живой замер: 183 279 байт (178,98 КБ) — впритык к 179. Варианты
    эмодзи без нужды снял. Запас после подъёма до 180 — 1 041 байт. Дальше —
    делить обвязку модернизации на ленивый кусок, а не поднимать потолок."""
    _html, sp = real
    from services import miniapp_gzip
    total = len(miniapp_gzip.compress(sp.html.encode()))
    # Match the gzip path in mini_app_api. Measuring raw asset source counted
    # comments and indentation already removed by the production asset handler.
    for rel, transform in (("telegram-web-app.js", mm.strip_js), ("ui_kit.css", mm.strip_css)):
        asset = mm.safe(transform, _read(rel), rel)
        total += len(miniapp_gzip.compress(asset.encode(), static_js=rel.endswith(".js")))
    # Официальный SDK https://telegram.org/js/telegram-web-app.js обновлён:
    # Serverless.call и актуальный контракт Mini Apps. SDK gzip вырос с 18438
    # до 20951 байт (+2513). HTML: 158046 → 158087 (+41), прочие стили те же.
    # Полный замер на ddb7537b: 181331 → 183885; потолок 180 КБ = 184320.
    #
    # 02.12.2026, слияние канона в тред полировки: 180 -> 183 КБ. Канон вырос
    # ещё на пять коммитов (классификация ошибок _httpRu по коду ответа живёт
    # в boot-куске), а слой модернизации (иконки, modernizeChrome) на ЭТОЙ
    # ветке тоже в первом открытии — отсюда sp.html 158087 -> 160503 (+2416),
    # SDK 20951, стили 4887. Живой замер после слияния: 186 341 байт
    # (181,97 КБ). Мой контактный батч (gem/seg-opt/kpi-lbl) в index — 85 байт;
    # остальное принёс канон. Потолок 183 КБ = 187 392, запас 1 051 байт.
    #
    # 05.12.2026, «База согласий» на экране инвайта: 183 -> 184 КБ. Канон
    # пришёл на 187 383 байта — 9 байт до потолка. Блок сведён к минимуму:
    # в index.html только заголовок раскрывашки и пустой контейнер, разметка
    # строится при открытии, а шесть функций свернуты в одну (каждое имя
    # ленивой функции — строка в карте первого открытия). Остаток — 13 байт
    # (замер 187 396). Потолок 184 КБ = 188 416, запас 1 020 байт.
    #
    # 06.12.2026, влив круга 14: 184 -> 185 КБ. Канон пришёл на 187 473 байта
    # (запас был 943). Круг добавил в первое открытие 1 462 байта: плитка и
    # экран «Оживление» своих каналов, окно запуска сессии, секция
    # подтверждённых изменений позиций, чип «Рынок» на рекламе и секция
    # квоты ИИ в админке — всё это разметка index.html, то есть boot-кусок.
    # Живой замер: 188 935. Потолок 185 КБ = 189 440, запас 505 байт.
    #
    # 06.12.2026, круг 15: 185 -> 186 КБ. База ветки — 188 935 байт (запас
    # был 505). Числа на плитках каталога добавили 575 байт: подключение
    # `screens/catalog_counters.js` и его имена в карте первого открытия плюс
    # вызов на открытии каталога и вызов предложения Хранилища. Срезать
    # комментарии не помогло — замер смотрит на boot-кусок, а не на весь
    # index. Живой замер: 189 510. Потолок 186 КБ = 190 464, запас 954 байта.
    #
    # 06.12.2026, круг 16: 186 -> 187 КБ. База ветки (358e3fb6, круг 15 влит)
    # замерена этим же кодом с потолком, опущенным до единицы: 190 379 байт,
    # то есть под потолком 190 464 оставалось 85 БАЙТ — круг пробил бы его
    # почти любой правкой. Круг 16 добавил 309 байт: честные сообщения вместо
    # пустых блоков в девяти местах (каждое — текст причины и кнопка повтора),
    # кнопки догрузки у выбора флота и у памяти ботов, глобал CW_ACC_TOTAL.
    # Живой замер: 190 688 (186,2 КБ). Потолок 187 КБ = 191 488, запас 800.
    #
    # 06.12.2026, круг 18: 187 -> 189 КБ. Весь прирост — разметка index.html,
    # то есть boot-кусок: плитка и экран «Охрана чатов» (тело экрана и вся
    # логика живут в `screens/chat_guard.js` и в первое открытие не входят),
    # секция пересчёта в карточке экосистемы, выбор баз для новой базы
    # аудитории и строка «показано N из M» в выборе каналов для публикации.
    # Живой замер: 192 362. Потолок 189 КБ = 193 536, запас 1 174 байта.
    #
    # 13.12.2026, круг 24: 189 -> 190 КБ, живой замер 193 536 (ровно в потолок,
    # то есть запаса не осталось вовсе). Весь прирост — снова разметка
    # index.html: блок оценки здоровья с кнопкой самопочинки, раскрывающаяся
    # сводка «что чаще всего срывается» в журнале операций, флажок
    # авто-ведения в карточке экосистемы, чип «Личные» в фильтре контактов и
    # поля артикула с описанием в карточке товара. Ни одно из пяти не
    # украшение: четыре закрывают умение, которое было только в боте или
    # только на сервере. Следующий упор закрывать не цифрой: разметку редких
    # экранов (нотариус, облако, витрина) пора уносить из boot-куска так же,
    # как уже унесена их логика.
    # 07.12.2026, модуль «Ферма отлёжки»: 189 -> 190 КБ. Обе величины замерены
    # этим же кодом: канонная ветка (8ee4095) — 192 613 байт, то есть запас под
    # 193 536 был 923 байта; с модулем — 193 549. Прирост 936 байт при том, что
    # ТЕЛО экрана в первое открытие не входит: оно целиком в ленивом куске
    # `screens/resource_farm.js`. В boot-кусок попадают только плитка (34
    # байта), описание модуля (70), имена трёх операций (53) и регистрация
    # самого куска (остальное) — то есть цена одного нового раздела, а не его
    # кода. Что можно было ужать без потери смысла, ужато до подъёма: описание
    # модуля и имена операций укорочены (15 байт); больше в boot-куске нашего
    # ничего нет. Потолок 190 КБ = 194 560, запас 1 011 байт.
    #
    # 09.12.2026, влив открытых PR в канон (#370 честный статус провайдеров ИИ,
    # #371 модуль «Предохранитель темпа», #372 быстрый старт операции): 190 ->
    # 191 КБ. Канонная ветка (bf9e9f04) замерена этим же кодом — 194 352 байта,
    # то есть под потолком 194 560 оставалось всего 208. #371 — новый раздел:
    # в boot-кусок вошли только плитка «⏱ Темп и состояние» в карте первого
    # открытия, её комментарий и регистрация ленивого куска; ТЕЛО экрана и вся
    # логика живут в `screens/pace_guard.js` и в первое открытие не входят.
    # #370 и #372 трогают services/ и ленивые куски, в boot почти не прибавив.
    # Суммарный прирост boot — 210 байт (живой замер 194 562), и 208-байтного
    # запаса на него не хватило на 2 байта. Потолок 191 КБ = 195 584,
    # запас 1 022 байта.
    #
    # 14.12.2026, слияние круга 28 с канонной веткой: 191 -> 193 КБ. Обе
    # стороны замерены ЭТИМ ЖЕ кодом в отдельных worktree, а не списаны на
    # слияние целиком: страница первого открытия у ветки круга 28 — 171 585
    # байт, у канона — 172 728, у слияния — 174 073. То есть слияние прибавило
    # 2 488 байт к своей стороне и 1 345 к канонной, а полный замер первого
    # открытия (страница + загружаемые на старте куски) даёт 196 704 против
    # 194 216 и 195 359 у сторон. Прибавка — не новый жир, а СУММА двух
    # независимых веток: у канона это ферма отлёжки, маршруты уведомлений,
    # полные ограничения Telegram, стол лидов и предохранитель темпа, у нас —
    # круги 23-28. Ни одна строка не удалена сознательно (указание владельца
    # «главное не затереть ничью работу»), резать было нечего: мёртвых правил
    # CSS нет (сторож зелёный), семь копий имени канала в этом же круге уже
    # сведены в общую дверь `chanName`. Потолок 193 КБ = 197 632,
    # запас 928 байт.
    # 14.12.2026: 191 -> 198 КБ, и это ПЕРЕНОС, а не рост. Список старта
    # (mini_app/lazy_boot.txt) устарел на 33 функции, которые зовёт главная
    # (значки вкладок, «Итоги», закреплённое и «продолжить»). Каждая из них
    # уходила в ленивый кусок, и старт докачивал эти куски СИНХРОННО, по
    # одному, по 12–40 КБ — плюс один запрос по всему документу в
    # renderFrequent будил всю отложенную разметку (восемь кусков). Замер
    # deploy/scripts/cold_start.mjs (Slow 4G, CPU ×4, gzip): главный экран
    # 7,0 с и 583 КБ до него -> 2,0 с и 257 КБ. Цена — +5 КБ в странице
    # (живой замер 201 717 байт): эти функции всё равно качались до главной,
    # только теперь одним ответом, а не восемью последовательными. Бюджет
    # сам по себе — не цель: мерить надо время до главного экрана.
    # Потолок 198 КБ = 202 752, запас 1 035 байт.
    #
    # 14.12.2026, модуль «Конструктор сообществ»: 198 -> 199 КБ. Канон
    # (2f0056f) замерен этим же кодом — 202 406 байт, запас под 202 752 был
    # 346 байт. Модуль добавил 876 байт: плитка, описание модуля, имена трёх
    # операций и регистрация ленивого куска `screens/community_builder.js`.
    # Перед подъёмом ужато: справочники экрана собраны в функцию (уехали в
    # кусок), ссылки-значения на функции заменены вызовами — без этого в
    # boot оставалось 14 функций экрана (+11,6 КБ). Потолок 199 КБ = 203 776,
    # запас 494 байта.
    #
    # 19.12.2026, «Запуск точки» у менеджера продаж: 199 -> 200 КБ. Канон
    # (база этой ветки) замерен этим же кодом — 203 750 байт, запас под
    # 203 776 был 26 байт: его съели чужие влитые правки. Код раздела целиком
    # ушёл в ленивый кусок; в странице остались только имена его функций в
    # карте кусков. Перед подъёмом ужато: девять функций собраны в четыре
    # (spPrice/spAuto/spCopy с шагом), константы и состояние — внутрь
    # функций. Итог 203 777 байт (+27). Потолок 200 КБ = 204 800, запас
    # 1 023 байта.
    #
    # 24.12.2026, «Проект сети» в модуле «Гео-сеть»: 200 -> 201 КБ. Канон
    # (5b12929) замерен этим же кодом — 204 210 байт, запас под 204 800 был
    # 590. Раздел добавил 767 байт: регистрацию вкладки и имена функций трёх
    # ленивых кусков; ни одна функция экрана в страницу не попала. Перед
    # подъёмом ужато 1 659 байт: справочники собраны в функции, ссылки-значения
    # заменены вызовами, стили вынесены в geo_os.css, который грузится при
    # первом открытии раздела. Итог 204 977 байт.
    #
    # 24.12.2026, слияние с переносом кругов 23-28: 201 -> 203 КБ. Обе стороны
    # поднимали этот потолок независимо, поэтому цифра здесь не сумма двух
    # записей, а ЗАМЕР слияния тем же кодом: 206 854 байта. Мои круги дали
    # 1 397 байт РАЗМЕТКИ новых разделов (стол лидов, наблюдение за каналами,
    # теги подписчиков, вторая выгрузка флота) и имён их функций в карте
    # кусков: код экранов целиком уехал в screens/leads.js, screens/follows.js
    # и соседние модули, в странице от него не осталось ничего. Перед подъёмом
    # ужато то, что ужималось: экран «Здоровье инфраструктуры» и предохранитель
    # Ban Weather вынесены в screens/infra.js, теги и подпись отбора сеттера —
    # в screens/app_bot_tools.js, мёртвые правила .btn-mini-s и .btn-mini
    # удалены; монолит от этого ушёл под свой храповик. Резать разметку нельзя:
    # у каждого раздела это шапка и пустой контейнер.
    # Потолок 203 КБ = 207 872, запас 1 018 байт.
    #
    # 25.12.2026, круг 31: 203 -> 204 КБ. Канон (581eaea3) замерен этим же
    # кодом — 207 798 байт, запас под 207 872 был 74 байта. Круг добавил
    # 217 байт в страницу: имя BOT_PICK_LIMIT с объяснением (одно число
    # вместо разнобоя в четырнадцати выпадашках ботов) и BOT_COUNTS для
    # срезов по всему парку. Остальное уехало в ленивые куски: страницы
    # «Входящих», споров площадки, планов Гео-сети, каталога городов и
    # журнала жалоб — ни одной их функции в странице нет, состояние журнала
    # нарочно живёт на объекте, а не переменной модуля, чтобы не платить
    # байтами первого открытия. Итог 208 015 байт. Потолок 204 КБ = 208 896,
    # запас 881 байт.
    # 27.12.2026, круг 32: 204 -> 205 КБ. Канон этим же кодом — 208 895 байт,
    # запас под 208 896 был ОДИН байт. Круг добавил в страницу 58 байт: дверь
    # `deals_stale` в карте открывашек «Итогов» — карточка «Сделки без
    # движения» обязана вести к самим забытым сделкам, а не к полной доске.
    # Карта `_UD_SCREENS` — объект верхнего уровня, и ленивой нарезке она не
    # поддаётся: её читает и экран «Итоги», и «Сводка». Унести её в функцию
    # (и тем освободить сразу ~700 байт) — отдельная работа: за неё держатся
    # mini_app/screens/summary.js и tests/test_dashboard_attention.py, и
    # смешивать её с правкой двери значит проверять две вещи одним тестом.
    # Итог 208 953 байта. Потолок 205 КБ = 209 920, запас 967 байт.
    #
    # 27.12.2026, круг 32, улучшение 25: 205 -> обратно 204 КБ. Та самая
    # отдельная работа и сделана: карта открывашек `_UD_SCREENS` переехала в
    # функцию `_udScreens()` и уезжает в ленивый кусок «Итогов», а «Сводка»
    # зовёт её через `window` — голая ссылка на имя вернула бы карту в
    # страницу. Замерено этим же кодом: 208 953 -> 208 706 байт, освобождено
    # 247. Это меньше обещанных ~700: карта однообразна, и gzip её и так
    # хорошо жал. Потолок 204 КБ = 208 896, запас 190 байт.
    #
    # 28.12.2026, круг 33: 204 -> 205 КБ, и это РОСТ, а не списание. Запас в
    # 190 байт съела подсистема обещаний: разметка экрана «Обещания» (шапка и
    # пустой контейнер — резать нечего), плитка в каталоге с её описанием,
    # тег скрипта и id места под живое число (`m-promises-val`). Итог
    # 208 959 байт. Укоротить описание плитки пробовали — страница от этого
    # ВЫРОСЛА на 90 байт: gzip дедуплицирует длинные описания между собой, и
    # короткое выпадает из общего словаря. Код экранов, как и обещано, целиком
    # в ленивых кусках: ни одной функции screens/promises.js в странице нет.
    # Потолок 205 КБ = 209 920, запас 961 байт.
    #
    # 29.12.2026, круг 34, улучшение 18: 205 -> 206 КБ. Канон (5b55b5c7)
    # замерен ЭТИМ ЖЕ кодом — 209 777 байт, то есть запас под 209 920 был 143
    # байта, и его съели чужие влитые правки. Круг до улучшения 17
    # включительно в бюджет не добавил ничего: его код целиком в ленивых
    # кусках. Улучшение 18 добавило 773 байта и добавило их ЧЕСТНО: подсказка
    # «когда у аудитории утро» живёт в окне рассылки, а `#bcastMbg` стоит в
    # списке старта (mini_app/lazy_boot.txt) — всё, что это окно зовёт,
    # остаётся в первом открытии по устройству, а не по недосмотру. Вынести
    # его в ленивый кусок нельзя, не вынув само окно из старта, а это отдельная
    # работа: за список старта держится холодный запуск (2,0 с до главного
    # экрана, deploy/scripts/cold_start.mjs), и трогать его заодно с правкой
    # подсказки значит проверять две вещи одним тестом.
    # Улучшения 19 и 20 добавили 9 байт на двоих: их код — в кусках инбокса и
    # воронки денег. Итог 210 559 байт. Потолок 206 КБ = 210 944, запас 385
    # байт. Следующий круг платит за это первым делом: либо окно рассылки
    # уезжает из старта, либо подсказка собирается из куска.
    #
    # 29.12.2026, круг 35, улучшение 1: 206 -> обратно 205 КБ, и долг
    # оплачен. Дело оказалось не в окне рассылки, а в одной строке:
    # `updateBcastTime._t` — счётчик запросов, лежавший НА САМОЙ ФУНКЦИИ.
    # Нарезка считает такое обращение ссылкой-значением (`sp.kept`:
    # «ссылка-значение (screens/app_channels.js)») и держит функцию в
    # странице целиком. Счётчик переехал в переменную модуля, и функция ушла
    # в кусок: замер тем же кодом 210 559 -> 209 819 байт, освобождено 740.
    # Потолок 205 КБ = 209 920, запас 101 байт — тонко, и следующее слияние
    # канона его, скорее всего, съест; тогда поднимать потолок честно.
    # Урок на будущее: место хранения одного числа стоит семьсот байт на
    # каждом открытии мини-аппа, если это место — сама функция.
    # 29.12.2026, круг 35, улучшение 8: 205 -> 206 КБ. A/B-варианты текста
    # рассылки добавили в страницу 111 байт: поля вариантов создаёт модуль
    # (монолиту index.html расти нельзя), но сам код постановки полей ленивая
    # нарезка оставляет в странице. Обёртку над openCmpModal и слежение за
    # `#cmpMbg` пробовал — и то и другое дороже (+409 и +121 байта
    # соответственно): ссылка-значение на функцию монолита и упоминание
    # загрузочного селектора пришпиливают код туда же. Замер: 209 819 байт до
    # улучшения, 209 930 после. Потолок 206 КБ = 210 944, запас 1 014 байт.
    # 30.12.2026, круг 37, улучшение 1: 206 -> 207 КБ, и потолок поднят НЕ
    # из-за этой правки. Замер тем же кодом: рабочая ветка БЕЗ правок круга —
    # 211 297 байт, то есть канон уже на 353 байта выше потолка 206 КБ
    # (210 944) — тест на каноне красный, его сделали чужие влитые правки.
    # Секция «Автопилот ассистента» в настройках добавила 290 байт: заголовок
    # секции сперва лежал в модульной константе `_APILOT_SEC`, и нарезка
    # держала её в странице (+110 байт сверху); константа стала функцией
    # `_apilotSec()` и ушла в кусок. Остальные 290 байт — `openSettings`
    # живёт в странице, а значит и всё, что она зовёт напрямую (та же причина
    # у соседнего `loadAiAdmin`). Итог 211 587 байт; потолок 207 КБ =
    # 211 968, запас 381 байт.
    # Следующая оплата долга: вынуть `openSettings` из страницы — тогда
    # уедут в кусок и обе ИИ-секции, и строки темы/зеркала/памяти форм.
    #
    # 30.12.2026, круг 37, улучшения 2–7: потолок НЕ поднят, и это замерено.
    # Улучшения 2–6 целиком в ленивых кусках, но каждое ИМЯ функции куска
    # стоит байтов в карте `M` на первом открытии: замер этим же кодом дал
    # 211 923 байта (запас под 211 968 — 45 байт). Улучшение 7 (параметры
    # устройства авторега) сперва добавило 67 байт — только именами. Их
    # урезали до 23: `loadAutoregDevice` стал `ardLoad`, строка объекта
    # собирается стрелкой внутри `_ardRender` вместо отдельной `_ardRow`, а
    # состояние лежит в `window._ARD` (объявление верхнего уровня ленивой
    # нарезке не поддаётся). Итог 211 946 байт, запас 22 БАЙТА — следующая
    # правка его съест, и тогда поднимать потолок честно.
    assert total < 207 * 1024, f"первое открытие {total // 1024} КБ — больше бюджета 207 КБ"


# ── Сервер ────────────────────────────────────────────────────────────────

pytest.importorskip("aiohttp")
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

from tests.test_miniapp_compression import _build_app  # noqa: E402


@pytest.fixture
async def client(monkeypatch):
    monkeypatch.delenv("MINIAPP_LAZY", raising=False)
    cli = TestClient(TestServer(_build_app()), auto_decompress=False)
    await cli.start_server()
    yield cli
    await cli.close()


async def _lazy_page(client, path="/miniapp"):
    for _ in range(300):
        r = await client.get(path, headers={"Accept-Encoding": "gzip"})
        body = gzip.decompress(await r.read()).decode()
        if "__lazyLoadAll" in body:
            return r, body
        await asyncio.sleep(0.1)
    raise AssertionError("ленивая страница так и не появилась")


async def test_server_serves_full_first_then_lazy_and_chunks(client):
    r = await client.get("/miniapp", headers={"Accept-Encoding": "gzip"})
    first = gzip.decompress(await r.read()).decode()
    assert "__lazyLoadAll" not in first          # нарезка ещё в фоне — полная страница
    r, body = await _lazy_page(client)
    assert r.headers["ETag"].endswith('-lz"')
    urls = re.findall(r'"(lazy/[0-9a-f]{16}\.js)"', body)
    assert len(urls) >= 5
    c = await client.get("/miniapp/" + urls[0], headers={"Accept-Encoding": "gzip"})
    assert c.status == 200
    assert "immutable" in c.headers["Cache-Control"]
    assert "javascript" in c.headers["Content-Type"]
    assert "function " in gzip.decompress(await c.read()).decode()
    again = await client.get("/miniapp/" + urls[0], headers={"If-None-Match": c.headers["ETag"]})
    assert again.status == 304
    assert (await client.get("/miniapp/lazy/0123456789abcdef.js")).status == 404
    # Полная — по ?full=1: ею страница лечит себя, если кусок не загрузился.
    rf = await client.get("/miniapp?full=1", headers={"Accept-Encoding": "gzip"})
    assert "__lazyLoadAll" not in gzip.decompress(await rf.read()).decode()
    assert rf.headers["ETag"] != r.headers["ETag"]


async def test_switch_off_serves_full(client, monkeypatch):
    await _lazy_page(client)
    monkeypatch.setenv("MINIAPP_LAZY", "0")
    r = await client.get("/miniapp", headers={"Accept-Encoding": "gzip"})
    assert "__lazyLoadAll" not in gzip.decompress(await r.read()).decode()


async def test_broken_split_falls_back_to_full(client, monkeypatch):
    def boom(*_a, **_k):
        raise ValueError("сбой разбора")
    monkeypatch.setattr(lz, "split_page", boom)
    await client.get("/miniapp")
    for _ in range(50):
        await asyncio.sleep(0.05)
    r = await client.get("/miniapp", headers={"Accept-Encoding": "gzip"})
    assert r.status == 200
    assert "__lazyLoadAll" not in gzip.decompress(await r.read()).decode()


async def test_chunk_before_any_page_warms_up_instead_of_404(monkeypatch):
    """Свежий процесс (деплой, другая реплика): страницу отдал не он, а кусок
    просят у него. Нарезка детерминирована — он режет сам и отдаёт кусок."""
    monkeypatch.delenv("MINIAPP_LAZY", raising=False)
    a = TestClient(TestServer(_build_app()), auto_decompress=False)
    await a.start_server()
    try:
        _r, body = await _lazy_page(a)
    finally:
        await a.close()
    url = re.findall(r'"(lazy/[0-9a-f]{16}\.js)"', body)[0]
    b = TestClient(TestServer(_build_app()), auto_decompress=False)
    await b.start_server()
    try:
        r = await b.get("/miniapp/" + url, headers={"Accept-Encoding": "gzip"})
        assert r.status == 200
        assert "function " in gzip.decompress(await r.read()).decode()
    finally:
        await b.close()


async def test_known_lazy_chunk_respects_explicit_gzip_refusal(client):
    _, body = await _lazy_page(client)
    path = "/miniapp/" + re.findall(r'"(lazy/[0-9a-f]{16}\.js)"', body)[0]
    r = await client.get(path, headers={"Accept-Encoding": "gzip;q=0"})
    assert r.status == 200
    assert r.headers.get("Content-Encoding") is None
    assert "function " in (await r.read()).decode("utf-8")
