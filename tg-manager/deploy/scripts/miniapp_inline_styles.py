"""Перенос повторяющихся inline-стилей мини-аппа в классы-утилиты.

Зачем. В разметке мини-аппа было ~5800 атрибутов `style="…"` (index.html и
screens/*.js), и почти все — одни и те же два десятка объявлений:
`width:100%`, `color:var(--hint)`, `margin-top:8px`, `flex:1`. Каждый экран
писал их руками, поэтому одинаковые подписи выходили 11, 12 и 13 px, а правка
вида требовала обойти сотни мест.

Что делает. Каждое разрешённое объявление `свойство:значение`, которое
встречается не меньше MIN_USES раз, становится классом `.u-…` в
`mini_app/ui_utils.css`, а у тега оно переезжает из `style` в `class`. Если в
`style` ничего не осталось — атрибут убирается.

Почему вид не меняется. Inline-стиль сильнее любого селектора, а класс —
нет. Поэтому правило утилиты пишется как `:is(.u-x,#_u#_u#_u){…}`: у `:is()`
специфичность самого сильного аргумента, то есть три id. Такой селектор
перебивает любые правила таблиц мини-аппа (там нет селекторов с тремя id), но
по-прежнему уступает настоящему inline-стилю — то есть `el.style.color = …`
из JS действует так же, как раньше.

Что НЕ трогаем (и почему):
* `display`, `visibility`, `opacity`, позиции и размеры кроме `width:100%` —
  их переключает JS через `el.style`, и сторожа (зоны нажатия, чекбоксы)
  читают их из inline-стиля;
* `padding`, `height`, `min-height`, `cursor` — по ним меряют зоны нажатия;
* `font-weight` и `background:var(--bg2)` — на них есть селекторы
  `[style*="…"]` в index.html;
* стиль, где одно семейство свойств встречается дважды (`margin` и
  `margin-top`): порядок в атрибуте важен, а порядок классов — нет;
* тег с `id` или с `this` в обработчике: такой элемент JS может перекрасить
  через `el.className = …`, и класс-утилита потерялась бы;
* в коде (скрипты index.html и screens/*.js) — тег, в котором есть кавычка,
  обратная кавычка, `${`, `+` или `\\`: там разметка склеивается из кусков,
  и надёжно поставить класс нельзя.

Запуск:
    python deploy/scripts/miniapp_inline_styles.py          # отчёт
    python deploy/scripts/miniapp_inline_styles.py --apply  # переписать файлы
Повторный запуск безопасен: уже перенесённое не находится второй раз, а
ui_utils.css собирается заново по всем классам `u-…`, что есть в разметке.
"""
from __future__ import annotations

import collections
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
MINI = ROOT / "mini_app"
OUT_CSS = MINI / "ui_utils.css"
MIN_USES = 3

_STYLE = re.compile(r'(\s?)style="([^"]*)"')
_SCRIPT = re.compile(r"<script\b[^>]*>.*?</script>", re.DOTALL)
_SVG_TAGS = {"svg", "path", "circle", "rect", "line", "g", "text", "polyline",
             "polygon", "stop", "ellipse", "use", "defs", "lineargradient", "tspan"}
_VAL_OK = re.compile(r"^(?:[a-z0-9.%-]+|var\(--[a-z0-9-]+\))(?: (?:[a-z0-9.%-]+|var\(--[a-z0-9-]+\)))*$")
# Размер шрифта переносится только токеном шкалы (--fs-*, --ui-fs-*), а не пикселями.
_FS_TOKEN = re.compile(r"^var\(--(?:ui-)?fs(-[a-z]+)?\)$")
_EXCLUDED_PAIRS = {("background", "var(--bg2)")}

# Свойство → короткое имя в классе. Только эти свойства переносятся.
PROPS = {
    "color": "c", "background": "bg",
    "margin": "m", "margin-top": "mt", "margin-bottom": "mb",
    "margin-left": "ml", "margin-right": "mr",
    "gap": "gap", "flex": "f", "flex-wrap": "fw", "flex-shrink": "shrink",
    "flex-direction": "fd", "align-items": "ai", "justify-content": "jc",
    "white-space": "ws", "text-align": "ta", "font-size": "fs",
    "line-height": "lh", "width": "w", "min-width": "minw",
    "box-sizing": "bs", "word-break": "wb", "overflow-wrap": "ow",
    "text-overflow": "to", "letter-spacing": "ls",
}
# width — только «во всю ширину»: остальные ширины — размеры, их мерят сторожа.
_ONLY_VALUES = {"width": {"100%"}, "min-width": {"0"}}


def _family(prop: str) -> str:
    return prop.split("-")[0]


def parse_decls(style: str) -> list[tuple[str, str]] | None:
    out = []
    for raw in style.split(";"):
        raw = raw.strip()
        if not raw:
            continue
        if ":" not in raw:
            return None
        p, v = raw.split(":", 1)
        out.append((p.strip().lower(), v.strip()))
    return out


def pair_ok(p: str, v: str) -> bool:
    if p not in PROPS or (p, v) in _EXCLUDED_PAIRS:
        return False
    if p in _ONLY_VALUES and v not in _ONLY_VALUES[p]:
        return False
    if p == "font-size" and not _FS_TOKEN.match(v):
        return False
    return bool(_VAL_OK.match(v))


def class_name(p: str, v: str) -> str:
    # Размер шрифта — токен шкалы: var(--fs-sm) → u-text-sm, var(--ui-fs-sm) → u-text-ui-sm.
    t = re.fullmatch(r"var\(--(ui-)?fs(-[a-z]+)?\)", v) if p == "font-size" else None
    if t:
        return "u-text" + ("-ui" if t.group(1) else "") + (t.group(2) or "")
    v = re.sub(r"var\(--([a-z0-9-]+)\)", r"\1", v)
    v = v.replace("%", "p").replace(".", "_").replace(" ", "-")
    v = re.sub(r"(\d)px\b", r"\1", v)
    return f"u-{PROPS[p]}-{v}"


def _tag_bounds(text: str, pos: int) -> tuple[int, int] | None:
    start = text.rfind("<", 0, pos)
    if start < 0 or not re.match(r"<[A-Za-z]", text[start:start + 2]):
        return None
    if ">" in text[start:pos]:
        return None
    i, inq = pos, False
    while i < len(text):
        ch = text[i]
        if ch == '"':
            inq = not inq
        elif ch == ">" and not inq:
            return start, i + 1
        elif ch == "\n" and not inq and i - pos > 2000:
            return None
        i += 1
    return None


def _script_ranges(text: str, is_js: bool) -> list[tuple[int, int]]:
    if is_js:
        return [(0, len(text))]
    return [(m.start(), m.end()) for m in _SCRIPT.finditer(text)]


def _in_ranges(pos: int, ranges) -> bool:
    return any(a <= pos < b for a, b in ranges)


def candidates(text: str, is_js: bool):
    """(начало тега, конец тега, текст тега, объявления) — теги, где можно."""
    ranges = _script_ranges(text, is_js)
    for m in _STYLE.finditer(text):
        b = _tag_bounds(text, m.start())
        if not b:
            continue
        s, e = b
        tag = text[s:e]
        if tag.count('style="') != 1 or tag.count('class="') > 1:
            continue
        name = re.match(r"<([A-Za-z][\w-]*)", tag).group(1).lower()
        if name in _SVG_TAGS:
            continue
        if re.search(r"\sid=", tag) or re.search(r"\bon\w+=\"[^\"]*\bthis\b", tag):
            continue
        if _in_ranges(m.start(), ranges) and re.search(r"['`+\\]|\$\{", tag):
            continue
        if "${" in tag or "{{" in tag:
            continue
        decls = parse_decls(m.group(2))
        if not decls:
            continue
        fams = collections.Counter(_family(p) for p, _ in decls)
        if any(c > 1 for c in fams.values()):
            continue
        yield s, e, tag, decls


def files() -> list[pathlib.Path]:
    return [MINI / "index.html"] + sorted((MINI / "screens").glob("*.js"))


def count_pairs() -> collections.Counter:
    cnt: collections.Counter = collections.Counter()
    for f in files():
        t = f.read_text(encoding="utf-8")
        for _s, _e, _tag, decls in candidates(t, f.suffix == ".js"):
            for p, v in decls:
                if pair_ok(p, v):
                    cnt[(p, v)] += 1
    return cnt


def rewrite_tag(tag: str, decls, allowed) -> str:
    move = [(p, v) for p, v in decls if (p, v) in allowed]
    if not move:
        return tag
    keep = [f"{p}:{v}" for p, v in decls if (p, v) not in allowed]
    classes = [class_name(p, v) for p, v in move]
    if keep:
        tag = _STYLE.sub(lambda m: f'{m.group(1)}style="{";".join(keep)}"', tag, count=1)
    else:
        tag = _STYLE.sub("", tag, count=1)
    cm = re.search(r'class="([^"]*)"', tag)
    if cm:
        val = (cm.group(1).rstrip() + " " + " ".join(classes)).strip()
        tag = tag[:cm.start()] + f'class="{val}"' + tag[cm.end():]
    else:
        tag = re.sub(r"^(<[A-Za-z][\w-]*)", lambda m: f'{m.group(1)} class="{" ".join(classes)}"', tag, count=1)
    return tag


def apply(allowed: set) -> int:
    changed = 0
    for f in files():
        t = f.read_text(encoding="utf-8")
        out, last = [], 0
        for s, e, tag, decls in candidates(t, f.suffix == ".js"):
            if s < last:
                continue
            new = rewrite_tag(tag, decls, allowed)
            if new != tag:
                out.append(t[last:s])
                out.append(new)
                last = e
                changed += 1
        out.append(t[last:])
        nt = "".join(out)
        if nt != t:
            f.write_text(nt, encoding="utf-8")
    return changed


_HEADER = """/* Классы-утилиты мини-аппа: СОБРАН deploy/scripts/miniapp_inline_styles.py,
   руками не править — перезапустить скрипт.
   Каждый класс — одно объявление, бывшее inline-стилем. Селектор
   :is(.u-x,#_u#_u#_u) берёт специфичность трёх id: утилита перебивает любые
   правила таблиц, как перебивал inline-стиль, но уступает el.style из JS. */
"""


def used_classes() -> set[str]:
    found: set[str] = set()
    for f in files():
        for cls in re.findall(r'class="([^"]*)"', f.read_text(encoding="utf-8")):
            found.update(c for c in cls.split() if c.startswith("u-"))
    return found


def build_css(pairs) -> str:
    by_cls = {class_name(p, v): (p, v) for p, v in pairs}
    used = used_classes()
    lines = [_HEADER]
    for cls in sorted(c for c in used if c in by_cls):
        p, v = by_cls[cls]
        lines.append(f":is(.{cls},#_u#_u#_u){{{p}:{v}}}")
    return "\n".join(lines) + "\n"


def known_pairs() -> set:
    """Пары, уже записанные в ui_utils.css: при повторном запуске их классы
    остаются, даже если в разметке не осталось inline-повторов."""
    if not OUT_CSS.exists():
        return set()
    return {(p, v) for p, v in re.findall(r"\{([a-z-]+):([^}]+)\}", OUT_CSS.read_text(encoding="utf-8"))}


def main(argv) -> int:
    cnt = count_pairs()
    allowed = {k for k, n in cnt.items() if n >= MIN_USES} | known_pairs()
    total = sum(n for k, n in cnt.items() if k in allowed)
    print(f"утилит: {len(allowed)}, переносимых объявлений: {total}")
    if "--apply" in argv:
        n = apply(allowed)
        OUT_CSS.write_text(build_css(allowed), encoding="utf-8")
        print(f"переписано тегов: {n}; классов в {OUT_CSS.name}: {len(used_classes())}")
    else:
        for (p, v), n in cnt.most_common(30):
            print(f"{n:5} {p}:{v}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
