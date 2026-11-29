"""Разбор списка для инвайта из файла: текст, таблицы, документы, архивы.

Оператор часто держит аудиторию не текстом в сообщении, а файлом: выгрузка
парсера в .txt/.csv, таблица Excel, или SQLite-база (.db) от стороннего скрейпера.
Здесь — извлечение всех значений в один текст, который затем растаскивают
parse_user_refs / parse_phones (те же правила, что и для ручного ввода).

Чистые функции (байты → список) — тестируются без Telegram/бота.
"""
from __future__ import annotations

import logging
import re

from services import document_reader as _dr
from services.mass_inviter_engine import parse_user_refs, parse_phones

log = logging.getLogger(__name__)

# Лимит на размер файла (защита памяти). 25 МБ хватает на сотни тысяч строк.
MAX_FILE_BYTES = 25 * 1024 * 1024


# Слова заголовков таблиц: «Name», «Phone», «Username» — не ники людей.
_HEADER_WORDS = {
    "name", "first", "last", "middle", "full", "firstname", "lastname", "phone",
    "phones", "mobile", "number", "username", "user", "nickname", "nick", "login",
    "telegram", "email", "mail", "value", "label", "type", "notes", "note",
    "address", "city", "company", "organization", "title", "contact", "contacts",
    "client", "id", "user_id", "userid", "phone_number", "tg", "date", "status",
    "comment", "description", "bio", "group", "labels", "prefix", "suffix",
    "phonetic", "birthday", "website", "custom", "field", "formatted",
}
_SINGLE_RE = re.compile(r"^(?:@?[A-Za-z][A-Za-z0-9_]{2,31}|\+?\d[\d\s\-\(\)]*\d|\d+)$")
_AT_RE = re.compile(
    r"(?:(?<![\w@.])@|(?:https?://)?(?:t\.me|telegram\.me)/)([A-Za-z][A-Za-z0-9_]{3,31})\b")
_PHONE_IN_TEXT_RE = re.compile(r"\+?\d[\d\s\-\(\)]{8,}\d")


def _phone_or_self(v: str) -> str:
    """Номер — к единому виду (8XXXXXXXXXX → +7XXXXXXXXXX), как в импорте
    контактов; короткое число (id) и ник — как есть. Иначе «8 916 …» из файла
    уходил в инвайт как «+8916…» — чужая страна и несуществующий номер."""
    from services.contacts_hub.file_import import norm_phone
    digits = re.sub(r"\D", "", v)
    if v.startswith("@") or (len(digits) <= 10 and not v.startswith("+")):
        return v
    return norm_phone(v) or v


def cell_targets(cell: str, known_column: bool = False) -> list[str]:
    """Цели из ОДНОЙ ячейки/строки файла.

    Одно значение в ячейке (ник, id, номер) берётся как есть. А из
    многословного текста — описания, имени, заметки — только то, что
    помечено явно: @ник, ссылка t.me/… и телефон. Раньше файл растаскивался
    на слова, и каждое латинское слово из 3+ букв становилось «@ником»:
    заголовки «First Name» давали @First и @Name, описания — десятки
    чужих людей, которых инвайт пытался бы позвать.

    known_column — ячейка из колонки ника/id/телефона под заголовком: там
    короткий id и ник «telegram» — значения, а не год и не слово шапки.
    """
    v = (cell or "").strip()
    if not v:
        return []
    if _SINGLE_RE.match(v):
        bare = v.lstrip("@").lower()
        if known_column:
            return [_phone_or_self(v)]
        if not v.startswith("@") and bare in _HEADER_WORDS:
            return []
        if v.isdigit() and len(v) < 5:
            return []  # «2019», «111» — год и номер дома, а не id человека
        return [_phone_or_self(v)]
    out = ["@" + m for m in _AT_RE.findall(v)]
    out += [_phone_or_self(m.strip()) for m in _PHONE_IN_TEXT_RE.findall(v)]
    if not out and all(_SINGLE_RE.match(t) for t in re.split(r"[,;\s]+", v) if t):
        # Список через пробел/запятую в одной строке: «@a @b 123456».
        toks = [t for t in re.split(r"[,;\s]+", v) if t]
        if not any(t.lstrip("@").lower() in _HEADER_WORDS for t in toks):
            return toks
    return out


_ID_HEADERS = {"id", "user_id", "userid", "user id", "tg_id", "tg id",
               "telegram_id", "telegram id", "uid", "chat_id", "from_id"}


def _table_targets(table: list[list[str]]) -> list[str]:
    """Таблица → цели. С узнаваемым заголовком берутся только колонки ника,
    id и телефона: имя «Smith» и заметка «VIP» — не ники людей."""
    from services.contacts_hub.file_import import _clean_header, _looks_like_header
    start, cols = 0, None
    for i, row in enumerate(table[:10]):
        cmap = _looks_like_header(row)
        if cmap:
            ids = {j for j, h in enumerate(row) if _clean_header(str(h)) in _ID_HEADERS}
            picked = {j for j, f in cmap.items() if f in ("username", "phone")} | ids
            if picked:
                start, cols = i + 1, picked
            break
    out: list[str] = []
    for row in table[start:]:
        for j, cell in enumerate(row):
            if cols is None or j in cols:
                out.extend(cell_targets(cell, known_column=cols is not None))
    return out


def _lines_from_doc(doc: dict) -> list[str]:
    out: list[str] = []
    for table in doc["tables"]:
        out.extend(_table_targets(table))
    for line in (doc["text"] or "").splitlines():
        out.extend(cell_targets(line))
    return out


def _text_lines(filename: str, data: bytes) -> list[str]:
    """Текст/CSV: таблица, если у строк есть колонки, иначе построчно."""
    text = _dr.decode_text(data)
    name = (filename or "").lower()
    head = text[:4096]
    if name.endswith((".csv", ".tsv")) or "\t" in head or ";" in head:
        rows = _dr.csv_rows(text)
        if any(len(r) > 1 for r in rows[:20]):
            return _lines_from_doc({"tables": [rows], "text": ""})
    return _lines_from_doc({"tables": [], "text": text})


_BINARY_EXT = (".xlsx", ".xlsm", ".xls", ".ods", ".docx", ".pdf", ".db",
               ".sqlite", ".sqlite3", ".zip")


def extract_text(filename: str, data: bytes) -> str:
    """Файл (или архив с файлами) → цели по строке: ники, id, телефоны.

    Формат определяется по содержимому (`services.document_reader`), а не по
    расширению: Excel (все листы), OpenOffice, CSV/TSV в любой кодировке,
    SQLite, JSON, HTML, Word, PDF, текст. Excel-номер, лежащий числом,
    приходит без «.0» — иначе к номеру приписывался лишний ноль.
    """
    out: list[str] = []
    unsupported = None
    for member, blob in _dr.iter_documents(filename, data):
        k = _dr.kind(member, blob)
        if k == "text" and member.lower().endswith(_BINARY_EXT):
            # «Таблица», в которой нет таблицы: битый или не тот файл. Разбор
            # как текста дал бы мусор вместо честного «не прочитал».
            raise ValueError("файл повреждён или это не %s" % member.rsplit(".", 1)[-1])
        try:
            if k in ("text", "vcf"):
                out.extend(_text_lines(member, blob))
            else:
                out.extend(_lines_from_doc(_dr.read_document(member, blob)))
        except _dr.Unsupported as e:
            unsupported = e
        except Exception:
            if member == filename:
                raise
            log.debug("invite_list_parser: член архива пропущен")
    if not out and unsupported is not None:
        raise unsupported
    return "\n".join(out)


def parse_invite_file(filename: str, data: bytes, mode: str = "refs") -> list[str]:
    """Файл → список (@username/id при mode='refs', телефоны при mode='phones').

    Бросает ValueError с понятным текстом на пустой/битый/слишком большой файл.
    """
    if not data:
        raise ValueError("файл пустой")
    if len(data) > MAX_FILE_BYTES:
        raise ValueError(f"файл слишком большой (>{MAX_FILE_BYTES // (1024 * 1024)} МБ)")
    try:
        text = extract_text(filename, data)
    except _dr.Unsupported as e:
        raise ValueError(str(e))
    except Exception as e:
        log.warning("invite_list_parser: не разобрал %s: %s", filename, type(e).__name__)
        raise ValueError("не удалось прочитать файл (формат не поддержан или повреждён)")
    if mode == "phones":
        return parse_phones(text)
    return parse_user_refs(text)
