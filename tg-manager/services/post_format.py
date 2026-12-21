"""Форматирование постов под разметку Telegram.

Задача. Владелец пишет пост и хочет жирный, курсив, ссылки, цитату, спойлер —
всё, что сейчас умеет Telegram. Раньше композер мини-аппа слал голый текст как
HTML (`parse_mode=HTML`): одинокий «<» или «&» ломал отправку всем, а никакой
удобной разметки не было — только руками писать теги. Здесь мы принимаем
щадящую разметку владельца (Markdown-подобную плюс сами теги Telegram) и
превращаем её в БЕЗОПАСНЫЙ HTML, который уже понимают оба наших отправщика —
Bot API рассылок и Telethon публикаций в каналы (оба шлют с parse_mode=HTML).

Главный инвариант — строго не хуже прежнего:
  * обычный текст без разметки возвращается как есть (только спецсимволы
    экранируются, так что «5 < 10» больше не роняет отправку);
  * теги Telegram, набранные руками (`<b>…</b>`), сохраняются;
  * одиночные «<», «&», «>» и неизвестные теги экранируются и уходят как текст,
    а не как битый HTML.

Поддержанная разметка (то, что разрешает Telegram):
  **жирный**  __курсив__  ~~зачёркнутый~~  ||спойлер||  `моноширинный`
  ```блок кода```   [подпись](https://ссылка)   строка, начатая «> » — цитата.

Внешний текст — ДАННЫЕ, не инструкции: ничего не исполняем, href пропускаем
только http/https/tg, прочее экранируем. DB-запись у потребителей
параметризована ($1,$2…), поэтому SQL-инъекции тут не при чём — экранируем
ради самого Telegram, а не БД.
"""
from __future__ import annotations

import html as _html
import re
from typing import Optional

# Теги Telegram, которые можно вернуть из экранированного вида, если владелец
# написал их руками. Остальное останется экранированным текстом.
# См. https://core.telegram.org/bots/api#html-style
_ALLOWED_SIMPLE = (
    "b", "strong", "i", "em", "u", "ins", "s", "strike", "del",
    "code", "pre", "blockquote", "tg-spoiler",
)
# Открывающие/закрывающие простые теги в ЭКРАНИРОВАННОМ виде (&lt;b&gt; → <b>).
_RE_SIMPLE = re.compile(
    r"&lt;(/?)(" + "|".join(_ALLOWED_SIMPLE) + r")&gt;", re.IGNORECASE
)
# <blockquote expandable> — сворачиваемая цитата Telegram.
_RE_BQ_EXP = re.compile(r"&lt;blockquote expandable&gt;", re.IGNORECASE)
# html.escape(quote=False) не трогает «"», поэтому кавычки в тегах — обычные.
# <pre><code class="language-xxx"> для подсветки блока кода.
_RE_PRE_LANG = re.compile(
    r'&lt;code class="language-([a-z0-9+#.\-]{1,20})"&gt;',
    re.IGNORECASE,
)
# <span class="tg-spoiler"> — альтернативная запись спойлера.
_RE_SPAN_SPOILER = re.compile(
    r'&lt;(/?)span class="tg-spoiler"&gt;|&lt;/span&gt;',
    re.IGNORECASE,
)
# Ссылка, набранная тегом: <a href="http...">  (только http/https/tg).
_RE_A_OPEN = re.compile(
    r'&lt;a href="((?:https?|tg)://[^\s"&<>]+)"&gt;', re.IGNORECASE
)
_RE_A_CLOSE = re.compile(r"&lt;/a&gt;", re.IGNORECASE)

# ── Markdown-подобные формы ───────────────────────────────────────────────────
# Работают по уже экранированному тексту, поэтому внутри безопасно.
_RE_MD_PRE = re.compile(r"```(?:([a-z0-9+#.\-]{1,20})\n)?(.+?)```", re.DOTALL | re.IGNORECASE)
_RE_MD_CODE = re.compile(r"`([^`\n]+?)`")
_RE_MD_BOLD = re.compile(r"\*\*(\S.*?\S|\S)\*\*", re.DOTALL)
_RE_MD_ITALIC = re.compile(r"__(\S.*?\S|\S)__", re.DOTALL)
_RE_MD_STRIKE = re.compile(r"~~(\S.*?\S|\S)~~", re.DOTALL)
_RE_MD_SPOILER = re.compile(r"\|\|(\S.*?\S|\S)\|\|", re.DOTALL)
# [подпись](ссылка) — ссылка только http/https/tg.
_RE_MD_LINK = re.compile(r"\[([^\]\n]{1,256})\]\(((?:https?|tg)://[^\s)]+)\)")

_PLACEHOLDER_PRE = "\x00PRE{}\x00"
_PLACEHOLDER_CODE = "\x00CODE{}\x00"


def visible_text(message) -> str:
    """Голый видимый текст сообщения: для лимитов длины и проверок безопасности."""
    return str(getattr(message, "text", None) or getattr(message, "caption", None) or "")


def html_from_message(message) -> str:
    """Разметка владельца из bot-чата (entities) → HTML.

    Telegram отдаёт разметку, набранную в своём редакторе, отдельным списком
    entities рядом с голым текстом. aiogram сам собирает из них HTML
    (`message.html_text`), покрывая всё: жирный, курсив, подчёркнутый,
    зачёркнутый, спойлер, код, ссылки, цитату, кастом-эмодзи. Берём его; если
    по какой-то причине его нет — экранируем видимый текст, чтобы не сломать
    parse_mode=HTML.
    """
    out = getattr(message, "html_text", None)
    if out:
        return out
    return _html.escape(visible_text(message), quote=False)


def to_telegram_html(raw: Optional[str]) -> str:
    """Щадящую разметку владельца → безопасный HTML для Telegram.

    Строго не хуже голого текста: обычный текст не меняется (кроме экранирования
    «<», «>», «&»), поэтому пост с «<» больше не роняет отправку.
    """
    if not raw:
        return ""
    # 1. Экранируем всё — дальше работаем только по безопасному тексту.
    esc = _html.escape(str(raw), quote=False)

    # 2. Блоки и инлайн-код вынимаем ПЕРВЫМИ и прячем за плейсхолдеры, чтобы
    #    Markdown внутри кода не срабатывал (``` ```**нежирный**``` ```).
    stash: list[str] = []

    def _stash_pre(m: "re.Match[str]") -> str:
        lang, body = m.group(1), m.group(2)
        body = body.strip("\n")
        if lang:
            inner = f'<pre><code class="language-{lang.lower()}">{body}</code></pre>'
        else:
            inner = f"<pre>{body}</pre>"
        stash.append(inner)
        return _PLACEHOLDER_PRE.format(len(stash) - 1)

    def _stash_code(m: "re.Match[str]") -> str:
        stash.append(f"<code>{m.group(1)}</code>")
        return _PLACEHOLDER_CODE.format(len(stash) - 1)

    esc = _RE_MD_PRE.sub(_stash_pre, esc)
    esc = _RE_MD_CODE.sub(_stash_code, esc)

    # 3. Возвращаем теги Telegram, набранные руками.
    esc = _RE_BQ_EXP.sub("<blockquote expandable>", esc)
    esc = _RE_PRE_LANG.sub(lambda m: f'<code class="language-{m.group(1).lower()}">', esc)
    esc = _RE_SPAN_SPOILER.sub(
        lambda m: ("</span>" if m.group(0).lower().startswith("&lt;/span")
                   else f'<{m.group(1)}span class="tg-spoiler">'),
        esc,
    )
    esc = _RE_A_OPEN.sub(lambda m: f'<a href="{m.group(1)}">', esc)
    esc = _RE_A_CLOSE.sub("</a>", esc)
    esc = _RE_SIMPLE.sub(lambda m: f"<{m.group(1)}{m.group(2).lower()}>", esc)

    # 4. Markdown-подобные формы.
    esc = _RE_MD_LINK.sub(lambda m: f'<a href="{m.group(2)}">{m.group(1)}</a>', esc)
    esc = _RE_MD_BOLD.sub(lambda m: f"<b>{m.group(1)}</b>", esc)
    esc = _RE_MD_ITALIC.sub(lambda m: f"<i>{m.group(1)}</i>", esc)
    esc = _RE_MD_STRIKE.sub(lambda m: f"<s>{m.group(1)}</s>", esc)
    esc = _RE_MD_SPOILER.sub(lambda m: f'<tg-spoiler>{m.group(1)}</tg-spoiler>', esc)

    # 5. Цитата по строкам, начатым «> » (вместе идущие строки — одна цитата).
    esc = _blockquote_lines(esc)

    # 6. Возвращаем код из плейсхолдеров.
    for i, chunk in enumerate(stash):
        esc = esc.replace(_PLACEHOLDER_PRE.format(i), chunk)
        esc = esc.replace(_PLACEHOLDER_CODE.format(i), chunk)
    return esc


def _blockquote_lines(text: str) -> str:
    lines = text.split("\n")
    out: list[str] = []
    buf: list[str] = []

    def _flush() -> None:
        if buf:
            out.append("<blockquote>" + "\n".join(buf) + "</blockquote>")
            buf.clear()

    for ln in lines:
        # «> » или «&gt; » (экранированный) в начале строки — строка цитаты.
        m = re.match(r"^(?:&gt;|>)\s?(.*)$", ln)
        if m:
            buf.append(m.group(1))
        else:
            _flush()
            out.append(ln)
    _flush()
    return "\n".join(out)
