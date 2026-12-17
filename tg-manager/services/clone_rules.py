"""Правила клонирования своего контента: замены, свои ссылки, пропуск, тема, перевод.

ЗАЧЕМ. Клонер копировал пост как есть. Владелец, который ведёт несколько своих
каналов, переносит пост в другой канал почти всегда с правками: другая
ссылка на сайт или бота, другое название, другой язык, нужная тема форума.
Руками это правка каждого поста после копирования.

ЧТО УМЕЕТ (только режим копирования: пересылка показывает оригинал как есть):
  * замены «старое = новое» — по тексту и подписи к медиа;
  * замена всех ссылок на свою — и видимых адресов в тексте, и скрытых
    за словом (разметка «текст-ссылка»);
  * пропуск постов, в которых есть ссылка;
  * публикация в тему форума (ответ на её первое сообщение);
  * перевод на выбранный язык — переводчик передаёт вызывающий код.

РАЗМЕТКА. Смещения разметки Telegram считаются в единицах UTF-16. Текст
переводится в «суррогатное» представление Telethon, где один символ строки —
одна такая единица, и при каждой правке границы жирного, курсива и ссылок
сдвигаются вместе с текстом. Правка внутри выделенного куска растягивает
или сжимает его, а не рвёт.

ПЕРЕВОД. Сначала перевод, потом ссылки и замены: так замены и свои ссылки
точно стоят в итоговом тексте, а не в том, что модель решит с ними сделать.
Перевод не сохраняет разметку (смещения у переведённого текста другие), и
скрытые ссылки при переводе пропадают вместе с ней; видимые адреса остаются
в тексте и подменяются после перевода.

Чего НЕ делает: не подставляет имя и аватар автора оригинала, не обходит
запрет копирования в чужих чатах — клонер работает с источниками владельца.
"""
from __future__ import annotations

import copy
import re
import struct
from typing import Any, Awaitable, Callable, Optional

MAX_REPLACEMENTS = 50
MAX_RULE_LEN = 500

# Видимый адрес в тексте: со схемой, www. или t.me/ — то, что Telegram сам
# подсветил бы ссылкой. Без «голых» доменов: «example.com» в тексте — частая
# опечатка без пробела, а не ссылка, и её подмена портила бы обычные слова.
_URL_RE = re.compile(
    r"(?:https?://|www\.|(?:t|telegram)\.me/)[^\s<>\"'«»]+",
    re.IGNORECASE,
)
_TRAILING_PUNCT = ".,;:!?)]}…"

Translate = Callable[[str, str], Awaitable[Optional[str]]]

# Разметка Telethon различается по имени класса: модуль не импортирует
# telethon, чтобы его можно было проверять без клиента и без сети.
_TEXT_URL = "MessageEntityTextUrl"
_LINK_ENTITIES = {_TEXT_URL, "MessageEntityUrl"}


def add_surrogate(text: str) -> str:
    """Символ за пределами BMP → пара суррогатов: одна позиция строки = одна единица UTF-16.

    То же, что telethon.helpers.add_surrogate.
    """
    return "".join(
        "".join(chr(y) for y in struct.unpack("<HH", ch.encode("utf-16le")))
        if 0x10000 <= ord(ch) <= 0x10FFFF else ch
        for ch in text
    )


def del_surrogate(text: str) -> str:
    """Обратно к обычной строке (как telethon.helpers.del_surrogate)."""
    return text.encode("utf-16", "surrogatepass").decode("utf-16")


class CloneRulesError(ValueError):
    """Правила заданы неверно; текст — для владельца."""


def normalize_rules(raw: Any) -> dict[str, Any]:
    """Проверить и привести правила к одному виду. Пустые правила → {}.

    Вид: {"replace": [[старое, новое], ...], "link": str, "skip_links": bool,
    "topic_id": int, "translate_to": str}. Отсутствующие ключи не пишутся.
    """
    if raw in (None, "", {}):
        return {}
    if not isinstance(raw, dict):
        raise CloneRulesError("Правила клонирования переданы не словарём")
    out: dict[str, Any] = {}

    pairs = raw.get("replace") or []
    if not isinstance(pairs, list):
        raise CloneRulesError("Замены переданы не списком")
    if len(pairs) > MAX_REPLACEMENTS:
        raise CloneRulesError(f"Замен больше {MAX_REPLACEMENTS}")
    clean: list[list[str]] = []
    for pair in pairs:
        if (not isinstance(pair, (list, tuple)) or len(pair) != 2
                or not all(isinstance(x, str) for x in pair)):
            raise CloneRulesError("Замена — пара строк «старое = новое»")
        old, new = pair
        if not old:
            raise CloneRulesError("В замене пустое «старое»")
        if len(old) > MAX_RULE_LEN or len(new) > MAX_RULE_LEN:
            raise CloneRulesError(f"Замена длиннее {MAX_RULE_LEN} символов")
        clean.append([old, new])
    if clean:
        out["replace"] = clean

    link = raw.get("link")
    if link not in (None, ""):
        if not isinstance(link, str) or not _is_link(link.strip()):
            raise CloneRulesError("Своя ссылка должна начинаться с https:// или t.me/")
        out["link"] = link.strip()

    if raw.get("skip_links"):
        out["skip_links"] = True
    if out.get("skip_links") and out.get("link"):
        raise CloneRulesError("Либо пропускать посты со ссылками, либо менять ссылки на свою")

    topic = raw.get("topic_id")
    if topic not in (None, "", 0):
        try:
            topic_id = int(topic)
        except (TypeError, ValueError):
            raise CloneRulesError("Номер темы — целое число") from None
        if topic_id <= 0:
            raise CloneRulesError("Номер темы — положительное число")
        out["topic_id"] = topic_id

    lang = raw.get("translate_to")
    if lang not in (None, ""):
        if not isinstance(lang, str) or not re.fullmatch(r"[a-z]{2,3}(-[A-Za-z]{2,4})?", lang.strip()):
            raise CloneRulesError("Язык перевода — код вида en, de, pt-BR")
        out["translate_to"] = lang.strip()
    return out


def _is_link(value: str) -> bool:
    low = value.lower()
    return (low.startswith(("https://", "http://", "t.me/", "telegram.me/"))
            and not any(c.isspace() for c in value))


def _url_spans(text: str) -> list[tuple[int, int]]:
    spans = []
    for m in _URL_RE.finditer(text):
        start, end = m.start(), m.end()
        while end > start and text[end - 1] in _TRAILING_PUNCT:
            end -= 1
        if end > start:
            spans.append((start, end))
    return spans


def has_links(text: str, entities: Optional[list] = None) -> bool:
    """Есть ли в посте ссылка: видимый адрес или скрытая за словом."""
    if any(type(e).__name__ in _LINK_ENTITIES for e in entities or ()):
        return True
    return bool(_url_spans(text or ""))


def _copy_entity(entity: Any, offset: int, length: int, **changes: Any) -> Any:
    """Копия сущности с новыми границами; исходная разметка поста не меняется."""
    out = copy.copy(entity)
    out.offset, out.length = offset, length
    for key, value in changes.items():
        setattr(out, key, value)
    return out


def _apply_segments(text: str, entities: list, segments: list[tuple[int, int, str]]) -> tuple[str, list]:
    """Заменить непересекающиеся куски [start, end) суррогатного текста.

    Граница разметки внутри заменённого куска уходит к его краю: начало — к
    началу нового текста, конец — к концу. Сущность, от которой ничего не
    осталось, выбрасывается.
    """
    if not segments:
        return text, entities
    segments = sorted(segments)
    parts: list[str] = []
    shifts: list[tuple[int, int, int, int]] = []  # old_start, old_end, new_start, new_end
    pos = new_pos = 0
    for start, end, new in segments:
        parts.append(text[pos:start])
        new_pos += start - pos
        parts.append(new)
        shifts.append((start, end, new_pos, new_pos + len(new)))
        new_pos += len(new)
        pos = end
    parts.append(text[pos:])

    def move(p: int, is_end: bool) -> int:
        delta = 0
        for old_start, old_end, new_start, new_end in shifts:
            if p <= old_start and not (is_end and p == old_end):
                break
            if p >= old_end:
                delta = new_end - old_end
                continue
            return new_end if is_end else new_start
        return p + delta

    moved = []
    for e in entities:
        start = move(e.offset, False)
        end = move(e.offset + e.length, True)
        if end > start:
            moved.append(_copy_entity(e, start, end - start))
    return "".join(parts), moved


def _replacement_segments(text: str, pairs: list[list[str]]) -> list[tuple[int, int, str]]:
    """Все вхождения «старого», слева направо, длинное раньше короткого."""
    ordered = sorted(((add_surrogate(o), add_surrogate(n)) for o, n in pairs),
                     key=lambda p: -len(p[0]))
    segments = []
    i = 0
    while i < len(text):
        for old, new in ordered:
            if text.startswith(old, i):
                segments.append((i, i + len(old), new))
                i += len(old)
                break
        else:
            i += 1
    return segments


def _rewrite(text: str, entities: list, rules: dict) -> tuple[str, list]:
    """Ссылки и замены по суррогатному тексту; разметка едет вместе с текстом."""
    s = add_surrogate(text)
    ents = list(entities)
    link = rules.get("link")
    if link:
        s_link = add_surrogate(link)
        ents = [_copy_entity(e, e.offset, e.length, url=link)
                if type(e).__name__ == _TEXT_URL else e
                for e in ents]
        s, ents = _apply_segments(s, ents, [(a, b, s_link) for a, b in _url_spans(s)])
    if rules.get("replace"):
        s, ents = _apply_segments(s, ents, _replacement_segments(s, rules["replace"]))
    return del_surrogate(s), ents


async def apply_rules(text: str, entities: Optional[list], rules: dict, *,
                      translate: Optional[Translate] = None) -> Optional[tuple[str, list]]:
    """Текст и разметка поста после правил; None — пост пропустить.

    Перевод без переводчика или с пустым ответом — ошибка (CloneRulesError):
    молча выложить непереведённый пост хуже, чем не выложить.
    """
    text = text or ""
    ents = list(entities or [])
    if not rules:
        return text, ents
    if rules.get("skip_links") and has_links(text, ents):
        return None
    lang = rules.get("translate_to")
    if lang and text.strip():
        if translate is None:
            raise CloneRulesError("Перевод недоступен: не подключён переводчик")
        translated = await translate(text, lang)
        if not translated or not translated.strip():
            raise CloneRulesError(f"Перевод на {lang} не получен")
        text, ents = translated, []
    return _rewrite(text, ents, rules)


_TRANSLATE_SYSTEM = (
    "Ты переводчик постов Telegram-канала. Переведи текст пользователя на язык "
    "с кодом {lang}. Сохрани ссылки, @упоминания, #хэштеги, эмодзи и переносы строк "
    "как есть. Ответь только переводом, без пояснений и кавычек."
)

Complete = Callable[..., Awaitable[Optional[str]]]


async def _default_complete(prompt: str, **kw: Any) -> Optional[str]:
    from services import ai_gateway
    return await ai_gateway.complete(prompt, task=ai_gateway.TASK_ASSISTANT, **kw)


def make_translator(owner_id: int, *, complete: Optional[Complete] = None) -> Translate:
    """Переводчик для правила перевода через ИИ владельца.

    Один и тот же пост уходит в несколько каналов — переводим его один раз:
    ответы запоминаются на время операции (по тексту и языку). Пустой ответ не
    запоминается, чтобы следующая цель попробовала ещё раз.
    """
    call = complete or _default_complete
    memo: dict[tuple[str, str], str] = {}

    async def translate(text: str, lang: str) -> Optional[str]:
        key = (text, lang)
        if key in memo:
            return memo[key]
        out = await call(text, system=_TRANSLATE_SYSTEM.format(lang=lang), owner_id=owner_id,
                         max_tokens=min(4000, 300 + len(text) * 2), temperature=0.2,
                         timeout=60)
        out = (out or "").strip()
        if out:
            memo[key] = out
        return out or None

    return translate
