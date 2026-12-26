"""Оформление публикаций сообщества: разметка поста → сообщение Telegram.

ИИ-менеджер (и владелец в редакторе черновика) пишет текст в простой
«разметке поста» — её легко читать и править руками:

    > Крючок: одна мысль, ради которой стоит читать        → цитата
    >> Главная мысль                                        → крупная цитата
    | Шапка | таблицы |  … строки таблицы                    → таблица
    >>> Подробнее  … текст …  <<<                           → раскрывающийся блок
    ## Подзаголовок                                        → заголовок блока
    - пункт / 1. пункт                                     → список
    **жирный**, __курсив__, *курсив*, ~~зачёркнутый~~, ||спойлер||
    [текст](https://адрес)                                 → ссылка
    ![подпись](https://адрес-картинки)                     → картинка
    [[Текст кнопки|https://адрес]]                         → кнопка под постом
    ---                                                    → разделитель

Абзацы — через пустую строку. Старые черновики простым текстом остаются
корректными: это просто абзацы.

Из одной разметки собираются три вида сообщения:
  • ``rich``  — форматированное сообщение Telegram (sendRichMessage, Bot API
    10.1+): крупный заголовок, цитата, подзаголовки, списки, картинки,
    кнопки внутри поста и подпись — как в каналах с «журнальными» постами;
  • ``html``  — обычное сообщение с parse_mode=HTML: жирный заголовок,
    цитата, курсивная подпись, кнопки под сообщением;
  • ``plain`` — чистый текст без разметки: последний запасной вариант.

Безопасность: весь текст экранируется до вставки тегов, теги ставит только
этот модуль; ссылки и кнопки — только http(s) и tg://. Модель не может
подсунуть свой HTML: он экранируется как текст.
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

STYLES = {
    "rich": "Журнальное оформление Telegram: заголовок, цитата, подзаголовки, кнопки внутри поста",
    "html": "Классическое: жирный заголовок, цитата, выделения, кнопки под постом",
    "plain": "Простой текст без оформления",
}
DEFAULT_STYLE = "rich"
# Обычное сообщение: 4096 символов после разбора разметки (UTF-16).
MAX_TEXT = 4096
# Форматированное сообщение: 32768 символов текста (Bot API, Rich messages).
MAX_RICH = 32768
MAX_BUTTONS = 6
MAX_CARDS = 8                    # кнопок-разделов «кнопка + описание» в теле поста
MAX_BUTTON_TEXT = 40
MAX_TABLE_COLS = 6

_URL = re.compile(r"^(?:https?://|tg://)[^\s<>\"']+$", re.I)
_LINK = re.compile(r"\[([^\[\]\n]{1,300})\]\(([^()\s]{1,2000})\)")
_IMAGE_LINE = re.compile(r"^!\[([^\[\]\n]{0,300})\]\(([^()\s]{1,2000})\)$")
_BUTTON = re.compile(r"\[\[([^\[\]|\n]{1,120})\|([^\[\]\s|]{1,2000})\]\]")
_HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*#*$")
_BULLET = re.compile(r"^[-•*▪▫◦]\s+(.+)$")
_NUMBERED = re.compile(r"^(\d{1,3})[.)]\s+(.+)$")
_RULE = re.compile(r"^(?:-{3,}|\*{3,}|_{3,}|—{3,}|━{3,})$")
# Порядок важен при совпадении начала: ** раньше *, __ раньше одиночных.
_EMPH: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("link", _LINK),
    ("b", re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", re.S)),
    ("s", re.compile(r"~~(?=\S)(.+?)(?<=\S)~~", re.S)),
    ("spoiler", re.compile(r"\|\|(?=\S)(.+?)(?<=\S)\|\|", re.S)),
    ("i", re.compile(r"__(?=\S)(.+?)(?<=\S)__", re.S)),
    ("i", re.compile(r"(?<![\w*])\*(?=[^\s*])([^*\n]+?)(?<=[^\s*])\*(?![\w*])")),
)


class Raw(str):
    """Текст участника (объявление, событие): выводится как есть, разметка
    поста в нём не действует — «**» и «[[…]]» остаются символами."""


def is_url(url: str) -> bool:
    return bool(_URL.match((url or "").strip()))


# ── Разбор разметки ──────────────────────────────────────────────────────────

@dataclass
class Block:
    kind: str                      # p | h | quote | aside | ul | ol | hr | img | table | details | btn
    lines: list[str] = field(default_factory=list)
    url: str = ""
    start: int = 1
    rows: list[list[str]] = field(default_factory=list)
    children: list["Block"] = field(default_factory=list)


@dataclass
class Action:
    """Кнопка действия под постом: callback (data) или ссылка (url).

    В оформленном сообщении — <tg-button> внутри поста (style="success" —
    зелёная), в обычном — кнопка клавиатуры под сообщением."""
    text: str
    data: str = ""
    url: str = ""
    style: str = ""


@dataclass
class Post:
    title: str
    blocks: list[Block]
    buttons: list[tuple[str, str]]
    signature: str = ""
    # Ряды кнопок действий (служебные посты бота: быстрые настройки чата).
    actions: list[list[Action]] = field(default_factory=list)


def parse(title: str, body: str, *, signature: str = "") -> Post:
    """Разметку — в блоки. Первая строка тела, повторяющая заголовок, —
    выбрасывается (раньше заголовок дублировали в тело)."""
    title = _strip_md_heading((title or "").strip())
    lines = (body or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    if lines and title and _plain_inline(_strip_md_heading(lines[0].strip())).strip() == _plain_inline(title).strip():
        lines.pop(0)
    buttons: list[tuple[str, str]] = []
    blocks = _parse_blocks(lines, buttons, nested=False)
    return Post(title=title, blocks=blocks, buttons=buttons[:MAX_BUTTONS], signature=(signature or "").strip())


def _table_row(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _parse_blocks(lines: list[str], buttons: list[tuple[str, str]], *, nested: bool) -> list[Block]:
    blocks: list[Block] = []

    def cur(kind: str) -> Block:
        if not blocks or blocks[-1].kind != kind or kind in ("h", "hr", "img"):
            blocks.append(Block(kind))
        return blocks[-1]

    gap = True
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        i += 1
        if not line:
            gap = True
            continue
        if not nested and line.startswith(">>>"):
            # Раскрывающийся блок «Подробнее»: до строки <<< или до конца.
            inner: list[str] = []
            while i < len(lines) and lines[i].strip() != "<<<":
                inner.append(lines[i])
                i += 1
            i += 1
            kids = _parse_blocks(inner, buttons, nested=True)
            if kids:
                b = Block("details", lines=[line[3:].strip() or "Подробнее"])
                b.children = kids
                blocks.append(b)
            gap = True
            continue
        if line == "<<<":
            continue
        btns = _BUTTON.findall(line)
        if btns and not _BUTTON.sub("", line).strip():
            # Кнопка, под которой сразу цитата-описание, — «карточка раздела»:
            # остаётся на своём месте в тексте (как в постах каналов с кнопкой
            # и описанием под ней). Остальные кнопки уходят вниз поста.
            nxt = next((x.strip() for x in lines[i:] if x.strip()), "")
            text, url = btns[0]
            if (not nested and len(btns) == 1 and nxt.startswith(">") and not nxt.startswith(">>")
                    and is_url(url) and text.strip()
                    and sum(1 for b in blocks if b.kind == "btn") < MAX_CARDS):
                blocks.append(Block("btn", lines=[text.strip()[:MAX_BUTTON_TEXT]], url=url.strip()))
                gap = False
                continue
            for text, url in btns:
                if is_url(url) and text.strip():
                    buttons.append((text.strip()[:MAX_BUTTON_TEXT], url.strip()))
            gap = True
            continue
        m = _IMAGE_LINE.match(line)
        if m and is_url(m.group(2)):
            b = cur("img")
            b.url, b.lines = m.group(2), ([m.group(1).strip()] if m.group(1).strip() else [])
            gap = True
            continue
        if _RULE.match(line):
            cur("hr")
            gap = True
            continue
        m = _HEADING.match(line)
        if m:
            cur("h").lines.append(m.group(1).strip())
            gap = True
            continue
        if line.startswith("|") and line.endswith("|") and len(line) > 2:
            row = _table_row(line)
            if all(re.fullmatch(r":?-{2,}:?", c) for c in row if c):
                continue          # строка-разделитель под шапкой
            if gap or not blocks or blocks[-1].kind != "table":
                blocks.append(Block("table"))
            if len(blocks[-1].rows) < 30:
                blocks[-1].rows.append(row[:MAX_TABLE_COLS])
            gap = False
            continue
        if line.startswith(">>"):
            text = line.lstrip(">").strip()
            if text:
                cur("aside").lines.append(text)
            gap = False
            continue
        if line.startswith(">"):
            text = line.lstrip(">").strip()
            if gap and blocks and blocks[-1].kind == "quote":
                blocks.append(Block("quote"))
            if text:
                cur("quote").lines.append(text)
            gap = False
            continue
        m = _BULLET.match(line)
        if m:
            cur("ul").lines.append(m.group(1).strip())
            gap = False
            continue
        m = _NUMBERED.match(line)
        if m:
            if not blocks or blocks[-1].kind != "ol":
                blocks.append(Block("ol", start=int(m.group(1))))
            blocks[-1].lines.append(m.group(2).strip())
            gap = False
            continue
        if gap or not blocks or blocks[-1].kind != "p":
            blocks.append(Block("p"))
        blocks[-1].lines.append(line)
        gap = False
    return [b for b in blocks if b.lines or b.rows or b.kind in ("hr", "img")]


def _strip_md_heading(s: str) -> str:
    m = _HEADING.match(s)
    s = m.group(1) if m else s
    if s.startswith("**") and s.endswith("**") and len(s) > 4:
        s = s[2:-2]
    return s.strip()


def clean_title(title: str) -> str:
    """Заголовок от модели — без разметки и обрамляющих кавычек."""
    t = _plain_inline(_strip_md_heading((title or "").strip().lstrip(">").strip()))
    if len(t) > 2 and t[0] + t[-1] in ('«»', '""', "''", "“”"):
        t = t[1:-1].strip()
    return t[:200]


# ── Строчное оформление ──────────────────────────────────────────────────────

def _inline(text: str, wrap: Callable[[str, str, str], str], esc: Callable[[str], str]) -> str:
    """Рекурсивный разбор выделений: самое раннее совпадение, внутри — снова.
    Так теги всегда вложены правильно, и Telegram не получит «<b><i></b></i>»."""
    out: list[str] = []
    pos = 0
    while pos < len(text):
        best: Optional[tuple[int, str, re.Match[str]]] = None
        for kind, rx in _EMPH:
            m = rx.search(text, pos)
            if m and (best is None or m.start() < best[0]):
                best = (m.start(), kind, m)
        if best is None:
            break
        start, kind, m = best
        out.append(esc(text[pos:start]))
        if kind == "link":
            label, url = m.group(1), m.group(2)
            inner = _inline(label, wrap, esc)
            out.append(wrap("a", inner, url) if is_url(url) else inner)
        else:
            out.append(wrap(kind, _inline(m.group(1), wrap, esc), ""))
        pos = m.end()
    out.append(esc(text[pos:]))
    return "".join(out)


def _esc(s: str) -> str:
    return html.escape(s, quote=False)


_TAGS = {"b": ("<b>", "</b>"), "i": ("<i>", "</i>"), "s": ("<s>", "</s>"),
         "spoiler": ("<tg-spoiler>", "</tg-spoiler>")}


def _html_wrap(kind: str, inner: str, url: str) -> str:
    if kind == "a":
        return f'<a href="{html.escape(url, quote=True)}">{inner}</a>'
    o, c = _TAGS[kind]
    return o + inner + c


def _plain_wrap(kind: str, inner: str, url: str) -> str:
    if kind == "a":
        return inner if inner.strip() == url else f"{inner} ({url})"
    return inner


def inline_html(text: str) -> str:
    if isinstance(text, Raw):
        return _esc(text)
    return _inline(text, _html_wrap, _esc)


def _plain_inline(text: str) -> str:
    if isinstance(text, Raw):
        return str(text)
    return _inline(text, _plain_wrap, lambda s: s)


def _u16(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


# ── Сборка сообщений ─────────────────────────────────────────────────────────

def _cut(text: str, budget: int) -> str:
    """Обрезка разметки по видимой длине на границе слова, с «…»."""
    if _u16(_plain_inline(text)) <= budget:
        return text
    if isinstance(text, Raw):
        units = text.encode("utf-16-le")[: max(budget - 1, 0) * 2].decode("utf-16-le", "ignore")
        return Raw(units.rsplit(" ", 1)[0].rstrip(" ,.;:—-") + "…") if units else Raw("")
    words = text.split(" ")
    while words and _u16(_plain_inline(" ".join(words))) > max(budget - 1, 0):
        words.pop()
    t = " ".join(words).rstrip(" ,.;:—-")
    # Обрезанное выделение не должно остаться без пары: снимаем разметку.
    if t.count("**") % 2 or t.count("__") % 2 or t.count("||") % 2 or t.count("~~") % 2:
        t = _plain_inline(t)
    return (t + "…") if t else ""


def _block_size(b: Block) -> int:
    """Видимая длина блока в обычном сообщении (с запасом на переносы)."""
    if b.kind == "table":
        return sum(sum(_u16(_plain_inline(c)) + 3 for c in r) + 3 for r in b.rows) + 2
    if b.kind == "details":
        return _u16(_plain_inline(b.lines[0])) + 2 + sum(_block_size(c) for c in b.children)
    if b.kind == "img":
        return _u16(_plain_inline(b.lines[0])) + 2 if b.lines else 0
    if b.kind == "btn":
        return _u16(b.lines[0]) + _u16(b.url) + 6
    return sum(_u16(_plain_inline(x)) + 3 for x in b.lines) + 2


def _fit(post: Post, budget: int, reserve: int) -> list[Block]:
    """Блоки, которые помещаются в лимит видимого текста. Хвостовой
    подзаголовок (призыв к действию) по возможности сохраняется."""
    left = budget - reserve
    tail: list[Block] = []
    if post.blocks and post.blocks[-1].kind == "h":
        tail = [post.blocks[-1]]
        left -= _block_size(tail[0])
    out: list[Block] = []
    for b in post.blocks[:len(post.blocks) - len(tail)]:
        size = _block_size(b)
        if size <= left:
            out.append(b)
            left -= size
            continue
        if b.kind in ("p", "quote", "aside", "ul", "ol") and left > 40:
            kept = Block(b.kind, url=b.url, start=b.start)
            for x in b.lines:
                need = _u16(_plain_inline(x)) + 3
                if need <= left:
                    kept.lines.append(x)
                    left -= need
                else:
                    cut = _cut(x, left - 3)
                    if cut:
                        kept.lines.append(cut)
                    left = 0
                    break
            if kept.lines:
                out.append(kept)
        break
    return out + tail


def _rich_block(b: Block) -> str:
    j = "<br>".join
    if b.kind == "p":
        return "<p>" + j(inline_html(x) for x in b.lines) + "</p>"
    if b.kind == "h":
        return f"<h3>{inline_html(b.lines[0])}</h3>"
    if b.kind == "quote":
        return "<blockquote>" + j(inline_html(x) for x in b.lines) + "</blockquote>"
    if b.kind == "aside":
        return "<aside>" + j(inline_html(x) for x in b.lines) + "</aside>"
    if b.kind == "ul":
        return "<ul>" + "".join(f"<li>{inline_html(x)}</li>" for x in b.lines) + "</ul>"
    if b.kind == "ol":
        start = f' start="{b.start}"' if b.start != 1 else ""
        return f"<ol{start}>" + "".join(f"<li>{inline_html(x)}</li>" for x in b.lines) + "</ol>"
    if b.kind == "hr":
        return "<hr/>"
    if b.kind == "img":
        cap = f"<figcaption>{inline_html(b.lines[0])}</figcaption>" if b.lines else ""
        return f'<figure><img src="{html.escape(b.url, quote=True)}"/>{cap}</figure>'
    if b.kind == "table":
        head, *rest = b.rows
        rows = ["<tr>" + "".join(f"<th>{inline_html(c)}</th>" for c in head) + "</tr>"]
        rows += ["<tr>" + "".join(f"<td>{inline_html(c)}</td>" for c in r) + "</tr>" for r in rest]
        return "<table>" + "".join(rows) + "</table>"
    if b.kind == "details":
        return (f"<details><summary>{inline_html(b.lines[0])}</summary>"
                + "".join(_rich_block(c) for c in b.children) + "</details>")
    if b.kind == "btn":
        return (f'<tg-button-row><tg-button type="url" style="success" url="{html.escape(b.url, quote=True)}">'
                f"{_esc(b.lines[0])}</tg-button></tg-button-row>")
    return ""


def to_rich_html(post: Post) -> str:
    """HTML для sendRichMessage (стиль «Rich HTML» из Bot API)."""
    parts: list[str] = []
    if post.title:
        parts.append(f"<h1>{inline_html(post.title)}</h1>")
    parts += [_rich_block(b) for b in _fit(post, MAX_RICH, 400)]
    for i, (text, url) in enumerate(post.buttons):
        style = ' style="success"' if i == 0 else ""
        parts.append(f'<tg-button-row><tg-button type="url"{style} url="{html.escape(url, quote=True)}">'
                     f"{_esc(text)}</tg-button></tg-button-row>")
    for row in post.actions:
        cells = "".join(_rich_action(a) for a in row if _action_ok(a))
        if cells:
            parts.append(f"<tg-button-row>{cells}</tg-button-row>")
    if post.signature:
        parts.append(f"<footer>{inline_html(post.signature)}</footer>")
    return "".join(parts) or "<p>…</p>"


_ACTION_STYLES = {"success", "danger", "primary"}


def _action_ok(a: Action) -> bool:
    """Callback ≤ 64 байт (предел Telegram) или ссылка http(s)/tg."""
    if not (a.text or "").strip():
        return False
    if a.data:
        return len(a.data.encode("utf-8")) <= 64
    return is_url(a.url)


def _rich_action(a: Action) -> str:
    style = f' style="{a.style}"' if a.style in _ACTION_STYLES else ""
    label = _esc(a.text.strip()[:MAX_BUTTON_TEXT])
    if a.data:
        return (f'<tg-button type="callback_data"{style} data="{html.escape(a.data, quote=True)}">'
                f"{label}</tg-button>")
    return f'<tg-button type="url"{style} url="{html.escape(a.url.strip(), quote=True)}">{label}</tg-button>'


def _keyboard(post: Post) -> Optional[dict[str, Any]]:
    rows: list[list[dict[str, str]]] = [[{"text": t, "url": u}] for t, u in post.buttons]
    for row in post.actions:
        cells = []
        for a in row:
            if not _action_ok(a):
                continue
            key, value = ("callback_data", a.data) if a.data else ("url", a.url.strip())
            cells.append({"text": a.text.strip()[:MAX_BUTTON_TEXT], key: value})
        if cells:
            rows.append(cells)
    return {"inline_keyboard": rows} if rows else None


def _first_image(post: Post) -> str:
    return next((b.url for b in post.blocks if b.kind == "img" and b.url.lower().startswith("http")), "")


def _classic_block(b: Block, wrap_html: bool, in_quote: bool = False) -> str:
    """Блок обычного сообщения. Внутри цитаты (раскрывающийся блок) вложенных
    цитат не бывает: Telegram их не принимает."""
    inl = inline_html if wrap_html else _plain_inline

    def bold(t: str) -> str:
        return f"<b>{inl(t)}</b>" if wrap_html else inl(t)

    def italic(t: str) -> str:
        return f"<i>{inl(t)}</i>" if wrap_html else inl(t)

    if b.kind == "p":
        return "\n".join(inl(x) for x in b.lines)
    if b.kind == "h":
        return bold(b.lines[0])
    if b.kind in ("quote", "aside"):
        body = "\n".join((italic(x) if b.kind == "aside" else inl(x)) for x in b.lines)
        if wrap_html and not in_quote:
            return f"<blockquote>{body}</blockquote>"
        return "❝ " + body
    if b.kind == "ul":
        return "\n".join("• " + inl(x) for x in b.lines)
    if b.kind == "ol":
        return "\n".join(f"{b.start + i}. {inl(x)}" for i, x in enumerate(b.lines))
    if b.kind == "hr":
        return "— — —"
    if b.kind == "img":
        cap = italic(b.lines[0]) if b.lines else ""
        return cap if wrap_html else "\n".join(x for x in (cap, b.url) if x)
    if b.kind == "btn":
        # Без rich-кнопок — жирная ссылка на своём месте, описание цитатой ниже.
        if wrap_html:
            return f'<b><a href="{html.escape(b.url, quote=True)}">{_esc(b.lines[0])} ↗</a></b>'
        return f"{b.lines[0]} ↗ {b.url}"
    if b.kind == "table":
        head, *rest = b.rows
        if not rest:
            return bold(" · ".join(head))
        lines = []
        for r in rest:
            first, *other = r + [""] * (len(head) - len(r))
            pairs = [f"{inl(h)}: {inl(v)}" for h, v in zip(head[1:], other) if v]
            lines.append("• " + bold(first) + (" — " + "; ".join(pairs) if pairs else ""))
        return "\n".join(lines)
    if b.kind == "details":
        inner = "\n\n".join(x for x in (_classic_block(c, wrap_html, True) for c in b.children) if x)
        if wrap_html and not in_quote:
            return f"<blockquote expandable>{bold(b.lines[0])}\n{inner}</blockquote>"
        return inl(b.lines[0]) + "\n" + inner
    return ""


def _classic(post: Post, wrap_html: bool) -> str:
    inl = inline_html if wrap_html else _plain_inline
    sig = _u16(_plain_inline(post.signature)) + 2 if post.signature else 0
    title = _u16(_plain_inline(post.title)) + 2 if post.title else 0
    btn = sum(_u16(t) + _u16(u) + 3 for t, u in post.buttons) if not wrap_html else 0
    out: list[str] = []
    if post.title:
        out.append(f"<b>{inl(post.title)}</b>" if wrap_html else _plain_inline(post.title))
    out += [_classic_block(b, wrap_html) for b in _fit(post, MAX_TEXT, title + sig + btn + 16)]
    if not wrap_html and post.buttons:
        out.append("\n".join(f"{t}: {u}" for t, u in post.buttons))
    if post.signature:
        out.append(f"<i>{inl(post.signature)}</i>" if wrap_html else inl(post.signature))
    text = "\n\n".join(x for x in out if x.strip()).strip() or "…"
    if not wrap_html and _u16(text) > MAX_TEXT:
        text = text[: MAX_TEXT - 1] + "…"
    return text


def build_attempts(title: str, body: str, *, style: str = DEFAULT_STYLE,
                   signature: str = "") -> list[tuple[str, str, dict[str, Any]]]:
    """Варианты отправки от лучшего к запасному: [(метод, вид, параметры)].

    Следующий вариант пробуется только если Telegram ОТКАЗАЛ в предыдущем
    (сообщение не создано) — см. community_builder.run_publish."""
    return attempts_for(parse(title, body, signature=signature), style)


def attempts_for(post: Post, style: str = DEFAULT_STYLE) -> list[tuple[str, str, dict[str, Any]]]:
    """Варианты отправки уже собранного поста (см. build_attempts)."""
    kb = _keyboard(post)
    img = _first_image(post)
    preview: dict[str, Any] = ({"url": img, "prefer_large_media": True, "show_above_text": True}
                               if img else {"is_disabled": True})
    attempts: list[tuple[str, str, dict[str, Any]]] = []
    if style == "rich":
        attempts.append(("sendRichMessage", "rich", {"rich_message": {"html": to_rich_html(post)}}))
    if style in ("rich", "html"):
        p: dict[str, Any] = {"text": _classic(post, True), "parse_mode": "HTML", "link_preview_options": preview}
        if kb:
            p["reply_markup"] = kb
        attempts.append(("sendMessage", "html", p))
    plain: dict[str, Any] = {"text": _classic(post, False), "link_preview_options": {"is_disabled": True}}
    if kb and post.actions:
        # Кнопки действий — суть служебного поста: без них простой текст бесполезен.
        plain["reply_markup"] = kb
    attempts.append(("sendMessage", "plain", plain))
    return attempts


def _preview_block(b: Block) -> str:
    j = "<br>".join
    if b.kind == "p":
        return "<p>" + j(inline_html(x) for x in b.lines) + "</p>"
    if b.kind == "h":
        return f'<div style="font-weight:600;margin-top:8px">{inline_html(b.lines[0])}</div>'
    if b.kind == "quote":
        return "<blockquote>" + j(inline_html(x) for x in b.lines) + "</blockquote>"
    if b.kind == "aside":
        return '<blockquote style="font-style:italic;font-size:1.08em">' + j(inline_html(x) for x in b.lines) + "</blockquote>"
    if b.kind in ("ul", "ol"):
        return f"<{b.kind}>" + "".join(f"<li>{inline_html(x)}</li>" for x in b.lines) + f"</{b.kind}>"
    if b.kind == "hr":
        return "<hr>"
    if b.kind == "img":
        # Картинки со своего сервера (/media/u/…) — относительным адресом:
        # мини-апп показывает только свои картинки (img-src 'self').
        path = urlsplit(b.url).path
        cap = f'<div style="color:var(--hint)">{inline_html(b.lines[0])}</div>' if b.lines else ""
        if re.fullmatch(r"/media/u/[A-Za-z0-9_-]{8,64}", path):
            return (f'<img src="{html.escape(path, quote=True)}" alt="" '
                    'style="max-width:100%;border-radius:10px;margin:4px 0">' + cap)
        return f'<div style="color:var(--hint)">🖼 {inline_html(b.lines[0]) if b.lines else _esc(b.url)}</div>'
    if b.kind == "table":
        return ('<table style="border-collapse:collapse">' + "".join(
            "<tr>" + "".join(f"<td>{inline_html(c)}</td>" for c in r) + "</tr>" for r in b.rows) + "</table>")
    if b.kind == "details":
        return (f"<details><summary>{inline_html(b.lines[0])}</summary>"
                + "".join(_preview_block(c) for c in b.children) + "</details>")
    if b.kind == "btn":
        return ('<div style="margin-top:8px;padding:8px;border-radius:12px;text-align:center;font-weight:600;'
                f'color:var(--green,#3a3);background:var(--bg2,rgba(127,127,127,.15))">{_esc(b.lines[0])} ↗</div>')
    return ""


def preview_html(title: str, body: str, *, signature: str = "") -> str:
    """Предпросмотр для мини-аппа: тот же разбор, теги веб-страницы.
    Весь текст экранирован здесь, сервером; ссылки — только http(s)/tg."""
    post = parse(title, body, signature=signature)
    parts: list[str] = []
    if post.title:
        parts.append(f'<div style="font-weight:700;font-size:1.35em;margin-bottom:6px">{inline_html(post.title)}</div>')
    parts += [_preview_block(b) for b in post.blocks]
    parts += [f'<div style="margin-top:6px;padding:6px;border-radius:8px;text-align:center;border:1px solid var(--hint)">{_esc(t)}</div>' for t, _u in post.buttons]
    if post.signature:
        parts.append(f'<div style="font-style:italic;color:var(--hint);margin-top:8px">{inline_html(post.signature)}</div>')
    # Ссылки предпросмотра открываются в новой вкладке, без доступа к окну мини-аппа.
    return "".join(parts).replace('<a href="', '<a target="_blank" rel="noopener noreferrer" href="')


# ── Объявления и события участников ─────────────────────────────────────────

def _raw_paragraphs(text: str) -> list[Block]:
    out: list[Block] = []
    for chunk in re.split(r"\n\s*\n", (text or "").strip()):
        lines = [Raw(x.strip()) for x in chunk.split("\n") if x.strip()]
        if lines:
            out.append(Block("p", lines=lines))
    return out


def listing_post(head: str, body: str, meta: list[str], hint: str, author: str, tags: list[str]) -> Post:
    """Объявление: заголовок, текст автора, факты списком, подсказка цитатой."""
    blocks = _raw_paragraphs(body)
    if meta:
        blocks.append(Block("ul", lines=[Raw(m) for m in meta]))
    if hint:
        blocks.append(Block("quote", lines=[Raw(hint)]))
    tail = [x for x in (f"Автор: {author}" if author else "", " ".join("#" + t for t in tags)) if x]
    return Post(title=Raw(head), blocks=blocks, buttons=[], signature=Raw(" · ".join(tail)) if tail else "")


def event_post(title: str, when: str, details: str) -> Post:
    blocks = [Block("quote", lines=[Raw("🕒 " + when)])] if when else []
    return Post(title=Raw("📅 " + title), blocks=blocks + _raw_paragraphs(details), buttons=[])


# ── Служебные сообщения конструктора (правила, описания разделов, навигация) ─

# Меняется, когда меняется вид служебных сообщений: отпечаток пункта плана
# становится другим, и следующее развёртывание обновит уже опубликованные.
BUILDER_FORMAT = "html-1"
_LABEL = re.compile(r"^([^\s:][^:\n]{0,40}):\s+(\S.*)$")


def builder_html(text: str, *, nav: bool = False) -> str:
    """Готовый простой текст конструктора → HTML для parse_mode=HTML.

    Первая строка — заголовок жирным; строка «Подпись:» — жирная; в строке
    «Метка: текст» жирная метка; в навигации «Раздел — описание» жирный раздел.
    Весь текст экранирован: это тексты владельца и шаблонов, не разметка."""
    out = []
    lines = (text or "").split("\n")
    for i, line in enumerate(lines):
        s = line.strip()
        if not s:
            out.append("")
        elif i == 0:
            out.append(f"<b>{_esc(s)}</b>")
        elif s.endswith(":") and len(s) <= 80:
            out.append(f"<b>{_esc(s)}</b>")
        elif nav and " — " in s:
            head, tail = s.split(" — ", 1)
            out.append(f"<b>{_esc(head)}</b> — {_esc(tail)}" if tail else f"<b>{_esc(head)}</b>")
        elif not nav and _LABEL.match(s) and not s.startswith(("•", "-", "http")) and not s[0].isdigit():
            m = _LABEL.match(s)
            out.append(f"<b>{_esc(m.group(1))}:</b> {_esc(m.group(2))}")
        else:
            out.append(_esc(s))
    return "\n".join(out).strip()


# ── Защита от выдуманных адресов ─────────────────────────────────────────────

def keep_known_links(body: str, allowed: set[str]) -> str:
    """Ссылки, картинки и кнопки из ответа модели остаются, только если их
    адрес есть в данных (источники). Выдуманный адрес — ссылка становится
    текстом, кнопка и картинка убираются."""
    allowed = {u.strip().rstrip("/") for u in allowed if u}

    def ok(url: str) -> bool:
        return url.strip().rstrip("/") in allowed

    lines = []
    for line in (body or "").split("\n"):
        s = line.strip()
        m = _IMAGE_LINE.match(s)
        if m and not ok(m.group(2)):
            continue
        if _BUTTON.search(s):
            s2 = _BUTTON.sub(lambda mm: mm.group(0) if ok(mm.group(2)) else "", s).strip()
            if not s2:
                continue
            line = s2
        line = _LINK.sub(lambda mm: mm.group(0) if ok(mm.group(2)) else mm.group(1), line)
        lines.append(line)
    return "\n".join(lines)


MARKUP_GUIDE = (
    "Оформи текст разметкой поста — по ней публикация получит оформление Telegram:\n"
    "• первая строка ответа — заголовок: коротко и цепко, без кавычек и разметки, можно капсом ключевое;\n"
    "• сразу за ним — вступление в 1–2 предложения обычным абзацем: зачем это читать "
    "(под ним встанет картинка);\n"
    "• дальше абзацы по 2–3 предложения, между абзацами — пустая строка;\n"
    "• **жирным** выдели 1–3 ключевых слова или цифры, не больше; __курсив__ — редко;\n"
    "• если в тексте есть смысловые части — подзаголовок строкой «## Подзаголовок»;\n"
    "• заголовок и каждый подзаголовок начни одним эмодзи по смыслу из набора Infragram — они выйдут "
    "фирменными объёмными значками: 📊 рынок, 📈 рост, 💰 деньги, 💼 сделки, 🤖 боты, ⚙ инструменты, "
    "🛒 покупки, 🚀 запуск, 💡 идея, 🔥 главное, ✅ итог, 🧠 знания, 📚 материалы, 🔬 эксперимент, "
    "🛡 безопасность, 📢 новости, 🔍 поиск, 📅 даты, 🏆 результат, 🤝 знакомства, 💬 обсуждение, 📌 важно; "
    "другие эмодзи не используй;\n"
    "• перечисления — строки, начинающиеся с «- » или «1. »;\n"
    "• главную мысль можно вынести крупной цитатой — строка с «>> » (не больше одной на пост);\n"
    "• сравнение по нескольким признакам — таблицей: строки вида «| Признак | Вариант А | Вариант Б |», "
    "первая строка — шапка;\n"
    "• если материал длинный, второстепенные детали спрячь под спойлер: строка «>>> Подробнее», "
    "дальше текст, в конце строка «<<<» — участник раскроет блок сам;\n"
    "• если пост ведёт в разделы сообщества или к материалам со ссылками из ДАННЫХ — сделай блок "
    "«## Куда дальше ↓», а в нём для каждого 2–4 пунктов две строки подряд: кнопка "
    "[[НАЗВАНИЕ|адрес]] и сразу под ней «> » с одним предложением, что там найдёт участник;\n"
    "• закончи коротким призывом к участникам отдельной строкой «## Призыв»;\n"
    "• ссылки — только [текст](адрес) и только на адреса из блока ДАННЫЕ; кнопки — тоже только "
    "с адресом из ДАННЫХ.\n"
    "Никакого другого Markdown и HTML."
)
