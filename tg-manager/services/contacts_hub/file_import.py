"""Импорт баз контактов из файла в хранилище (unified_contacts).

Владелец загружает документ с базой клиентов — CSV / Excel (все листы) /
OpenOffice / vCard / Word / PDF / HTML / JSON (выгрузка Telegram) / SQLite /
текст, или архив с ними, — где вперемешку имена, телефоны, ники, почты, адреса
и прочее. Файл читает общий `services.document_reader` (формат — по
содержимому, а не по расширению), а здесь «грамотно расшифровывается»:
колонки распознаются по заголовкам (рус/англ синонимы, заголовок ищется в
первых строках, служебные колонки вроде «Phone 1 - Label» отбрасываются), а без
заголовков — по виду данных (телефон, @ник, почта). Каждая запись ложится в
хранилище с разобранными полями; повтор по телефону — слияние, а не дубль.
Потом хранилище раскладывается по книгам всего флота существующим синком
(op contacts_sync).

Разбор — чистые функции (parse_contacts), без базы и сети: тестируются на месте.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid

from services import document_reader as _dr

log = logging.getLogger(__name__)

MAX_ROWS = 100_000

# Синонимы заголовков колонок (в нижнем регистре, рус + англ). Совпадение —
# точное или по началу, и выигрывает САМЫЙ ДЛИННЫЙ синоним: иначе «Telegram»
# брался телефоном (начинается на «tel»), а «Контактный телефон» — именем.
_H = {
    "username": ("username", "user name", "ник", "никнейм", "telegram", "телеграм",
                 "телеграмм", "tg", "тг", "логин", "юзернейм", "юзер",
                 "имя пользователя", "login", "handle"),
    "first_name": ("имя", "first", "firstname", "first name", "имя контакта",
                   "given name"),
    "last_name": ("фамилия", "last", "surname", "lastname", "last name",
                  "family name"),
    "patronymic": ("отчество", "patronymic", "middle name", "middle",
                   "additional name"),
    "name": ("фио", "имя фамилия", "name", "full name", "контакт", "клиент",
             "client", "customer", "получатель", "display name", "покупатель",
             "заказчик", "пользователь"),
    "phone": ("телефон", "тел", "phone", "номер", "mobile", "моб", "tel",
              "msisdn", "cell", "phone number", "номер телефона", "контактный",
              "контактный телефон", "whatsapp", "ватсап", "вотсап", "viber",
              "вайбер", "сотовый", "мобильный"),
    "email": ("почта", "email", "e-mail", "mail", "емейл", "эл. почта", "e mail",
              "электронная почта"),
    "address": ("адрес", "address", "город", "city", "addr", "адрес доставки"),
    "company": ("компания", "company", "организация", "org", "фирма", "ооо",
                "organization name", "organization"),
    "notes": ("заметк", "notes", "note", "комментар", "comment", "инфо", "info",
              "примечан", "описание", "description", "bio", "о себе"),
}

# Служебные колонки: метка/тип рядом со значением («Phone 1 - Label»), фонетика,
# приставки имени, должность. Их содержимое — не телефон и не адрес, а слово
# «Mobile» или «* myContacts», и раньше оно ложилось в телефон/адрес/имя.
_SKIP_HEADER = re.compile(
    r"(label|type|тип\b|метк|phonetic|prefix|suffix|приставк|суффикс|"
    r"\btitle\b|должност|file as|yomi|photo|фото|^date|^дата\b)", re.I)
# Части адреса Google («Address 1 - Street», «- City»…): дубли «- Formatted».
_ADDR_PART = re.compile(r"address\s*\d*\s*-", re.I)

_PHONE_RE = re.compile(r"\+?\d[\d\s\-\(\)]{7,}\d")
_EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}")
_USER_RE = re.compile(
    r"^(?:@|(?:https?://)?(?:t\.me|telegram\.me|telegram\.dog)/)"
    r"([A-Za-z][A-Za-z0-9_]{3,31})/?$", re.I)
_BARE_USER_RE = re.compile(r"^@?([A-Za-z][A-Za-z0-9_]{3,31})$")


def _blank_rec() -> dict:
    return {"phones": [], "emails": [], "addresses": [], "first_name": "",
            "last_name": "", "patronymic": "", "company": "", "notes": "",
            "display_name": "", "username": ""}


def norm_phone(raw: str) -> str:
    """Телефон → +7XXXXXXXXXX / цифры. Пусто, если это не номер."""
    s = _dr.cell_text(raw) if not isinstance(raw, str) else (raw or "").strip()
    if not s:
        return ""
    # Число из таблицы, прочитанное строкой «79090460428.0»: дробная часть —
    # артефакт типа, а не цифра номера.
    if re.fullmatch(r"\+?\d{10,15}\.0+", s):
        s = s.split(".", 1)[0]
    plus = s.lstrip().startswith("+")
    digits = re.sub(r"\D", "", s)
    if len(digits) < 10 or len(digits) > 15:
        return ""
    # Российские 8XXXXXXXXXX → +7XXXXXXXXXX; 10 цифр без кода → как есть.
    if not plus and len(digits) == 11 and digits[0] == "8":
        digits = "7" + digits[1:]
    return ("+" + digits) if (plus or len(digits) >= 11) else digits


def phones_in(val: str) -> list[str]:
    """Все номера ячейки: «+7 999 … ::: 8 912 …», через запятую, слэш, строки."""
    out: list[str] = []
    one = norm_phone(val)
    parts = [val] if one and not re.search(r"[,;/\n|]|:::", val) else (
        re.split(r":::|[,;/\n|]", val))
    for part in parts:
        p = norm_phone(part)
        cands = [p] if p else [norm_phone(m) for m in _PHONE_RE.findall(part)]
        for c in cands:
            if c and c not in out:
                out.append(c)
    return out


def norm_username(val: str, bare_ok: bool = True) -> str:
    """@ник / t.me/ник / ник → ник без @. Пусто, если это не ник Telegram."""
    s = (val or "").strip()
    m = _USER_RE.match(s)
    if m:
        return m.group(1)
    if bare_ok:
        m = _BARE_USER_RE.match(s)
        if m:
            return m.group(1)
    return ""


def _clean_header(cell: str) -> str:
    c = (cell or "").replace("﻿", "").replace("​", "").strip().strip('"\'')
    return " ".join(c.lower().split())


def _match_header(cell: str, first: bool = False) -> str | None:
    c = _clean_header(cell)
    if not c:
        return None
    if _SKIP_HEADER.search(c):
        return "skip"
    best, best_len = None, 0
    for field, syns in _H.items():
        for s in syns:
            if (c == s or c.startswith(s)) and len(s) > best_len:
                best, best_len = field, len(s) + (100 if c == s else 0)
    if best is None and first and len(c) > 2:
        # Мусор перед первым заголовком: выгрузка Google Контактов, открытая и
        # сохранённая не в той кодировке, начинается с «ыFirst Name».
        return _match_header(c[1:]) or _match_header(c.lstrip("ыЫ\x00ï»¿ ").strip())
    return best


def _looks_like_header(row: list[str]) -> dict[int, str]:
    """{индекс колонки → поле}, если строка похожа на заголовки."""
    out: dict[int, str] = {}
    for i, c in enumerate(row):
        f = _match_header(str(c), first=(i == 0))
        if f:
            out[i] = f
    hdr = {i: _clean_header(str(row[i])) for i in out}
    if any(out[i] == "address" and "formatted" in hdr[i] for i in out):
        for i in list(out):
            if (out[i] == "address" and _ADDR_PART.match(hdr[i])
                    and "formatted" not in hdr[i]):
                out[i] = "skip"
    # Заголовок, только если распознали хотя бы телефон, имя или ник.
    if any(v in ("phone", "name", "first_name", "username") for v in out.values()):
        return out
    return {}


def _row_to_contact(cells: list[str], colmap: dict[int, str]) -> dict:
    """Строка таблицы → контакт по карте колонок (или эвристике)."""
    rec = _blank_rec()
    name_parts = []
    for i, cell in enumerate(cells):
        val = _dr.cell_text(cell)
        if not val:
            continue
        field = colmap.get(i)
        if field == "skip":
            continue
        if field == "phone":
            for p in phones_in(val):
                if p not in rec["phones"]:
                    rec["phones"].append(p)
        elif field == "username":
            u = norm_username(val)
            if u and not rec["username"]:
                rec["username"] = u
            elif not u:
                # «Telegram: +7…» — в колонке ника лежит номер.
                for p in phones_in(val):
                    if p not in rec["phones"]:
                        rec["phones"].append(p)
        elif field == "email":
            for m in _EMAIL_RE.findall(val):
                if m not in rec["emails"]:
                    rec["emails"].append(m)
        elif field == "address":
            if val not in rec["addresses"]:
                rec["addresses"].append(val)
        elif field == "company":
            rec["company"] = rec["company"] or val
        elif field == "notes":
            rec["notes"] = (rec["notes"] + " " + val).strip()
        elif field == "first_name":
            rec["first_name"] = rec["first_name"] or val
        elif field == "last_name":
            rec["last_name"] = rec["last_name"] or val
        elif field == "patronymic":
            rec["patronymic"] = rec["patronymic"] or val
        elif field == "name":
            name_parts.append(val)
        else:
            # Колонка без карты: телефон, @ник, почта — по виду; иначе имя/заметка.
            ph = phones_in(val) if _PHONE_RE.search(val) or norm_phone(val) else []
            if ph and len(re.sub(r"[\d\s\-\(\)\+,;/]", "", val)) <= 2:
                for p in ph:
                    if p not in rec["phones"]:
                        rec["phones"].append(p)
                continue
            u = norm_username(val, bare_ok=False)
            if u:
                if not rec["username"]:
                    rec["username"] = u
                continue
            em = _EMAIL_RE.findall(val)
            if em and len(val) <= len(em[0]) + 2:
                for m in em:
                    if m not in rec["emails"]:
                        rec["emails"].append(m)
                continue
            if (not colmap and not name_parts and not any(ch.isdigit() for ch in val)
                    and len(val.split()) <= 4):
                name_parts.append(val)
            else:
                for p in ph:
                    if p not in rec["phones"]:
                        rec["phones"].append(p)
                for m in em:
                    if m not in rec["emails"]:
                        rec["emails"].append(m)
                rec["notes"] = (rec["notes"] + " " + val).strip()
    # Имя из "name" колонок, если нет отдельных first/last.
    full = " ".join(name_parts).strip()
    if full and not rec["first_name"] and not rec["last_name"]:
        bits = full.split()
        rec["last_name"] = bits[0] if len(bits) > 1 else ""
        rec["first_name"] = bits[1] if len(bits) > 1 else bits[0] if bits else ""
        if len(bits) > 2:
            rec["patronymic"] = bits[2]
    rec["display_name"] = (full or " ".join(
        x for x in (rec["first_name"], rec["patronymic"], rec["last_name"]) if x)).strip()
    if not rec["display_name"] and rec["username"]:
        rec["display_name"] = "@" + rec["username"]
    return rec


def _usable(rec: dict) -> bool:
    return bool(rec["phones"] or rec["display_name"] or rec["emails"] or rec["username"])


def _parse_table(rows: list[list[str]]) -> list[dict]:
    rows = [[_dr.cell_text(c) for c in r] for r in rows]
    rows = [r for r in rows if any(r)]
    if not rows:
        return []
    # Заголовок ищется в первых строках: над таблицей бывает название,
    # дата выгрузки или пустая шапка.
    colmap, start = {}, 0
    for i, r in enumerate(rows[:10]):
        colmap = _looks_like_header(r)
        if colmap:
            start = i + 1
            break
    body = rows[start:]
    out = []
    for r in body[:MAX_ROWS]:
        rec = _row_to_contact(r, colmap)
        if _usable(rec):
            out.append(rec)
    return out


def _decode(data: bytes) -> str:
    return _dr.decode_text(data)


def _parse_csv(data: bytes) -> list[dict]:
    return _parse_table(_dr.csv_rows(_decode(data)))


def _parse_xlsx(data: bytes) -> list[dict]:
    out: list[dict] = []
    try:
        for t in _dr.read_document("base.xlsx", data)["tables"]:
            out.extend(_parse_table(t))
    except Exception as e:
        log.debug("file_import: xlsx parse: %s", e)
    return out


_VCARD_ESC = re.compile(r"\\([\\;,nN])")
_VCARD_SEPARATOR = re.compile(r"(\\[\\;,nN]|;)")


def _unescape_vcard_text(value: str) -> str:
    return _VCARD_ESC.sub(lambda m: "\n" if m[1] in "nN" else m[1], value)


def _vcard_components(value: str) -> list[str]:
    fields, current = [], []
    for i, part in enumerate(_VCARD_SEPARATOR.split(value)):
        if i % 2 and part == ";":
            fields.append(_unescape_vcard_text("".join(current)).strip())
            current.clear()
        else:
            current.append(part)
    fields.append(_unescape_vcard_text("".join(current)).strip())
    return fields


def _parse_vcard(data: bytes) -> list[dict]:
    text = _decode(data)
    # Свёрнутые строки vCard: продолжение начинается с пробела.
    text = re.sub(r"\r?\n[ \t]", "", text)
    out = []
    for block in re.split(r"(?im)^BEGIN:VCARD[ \t]*\r?$", text)[1:]:
        if "END:VCARD" not in block.upper() and "TEL" not in block.upper():
            continue
        rec = _blank_rec()
        for line in block.splitlines():
            up = line.upper()
            val = line.split(":", 1)[1].strip() if ":" in line else ""
            if up.startswith("TEL"):
                p = norm_phone(_unescape_vcard_text(val))
                if p and p not in rec["phones"]:
                    rec["phones"].append(p)
            elif up.startswith("EMAIL"):
                val = _unescape_vcard_text(val)
                if val and val not in rec["emails"]:
                    rec["emails"].append(val)
            elif up.startswith("ADR"):
                a = " ".join(val.replace(";", " ").split())
                if a:
                    rec["addresses"].append(a)
            elif up.startswith("ORG"):
                rec["company"] = " ".join(filter(None, _vcard_components(val)))
            elif up.startswith("FN"):
                rec["display_name"] = _unescape_vcard_text(val)
            elif up.startswith(("X-TELEGRAM", "X-SOCIALPROFILE", "IMPP", "URL")):
                u = norm_username(val.split("telegram:", 1)[-1], bare_ok=False)
                if u and not rec["username"]:
                    rec["username"] = u
            elif up.startswith("NOTE"):
                rec["notes"] = (rec["notes"] + " " + _unescape_vcard_text(val)).strip()
            elif up.startswith("N:") or up.startswith("N;"):
                bits = _vcard_components(val)
                if bits and bits[0]:
                    rec["last_name"] = bits[0]
                if len(bits) > 1 and bits[1]:
                    rec["first_name"] = bits[1]
                if len(bits) > 2 and bits[2]:
                    rec["patronymic"] = bits[2]
        if not rec["display_name"]:
            rec["display_name"] = " ".join(
                x for x in (rec["first_name"], rec["last_name"]) if x).strip()
        if _usable(rec):
            out.append(rec)
    return out


_AT_USER_RE = re.compile(
    r"(?:(?<![\w@.])@|(?:https?://)?(?:t\.me|telegram\.me)/)([A-Za-z][A-Za-z0-9_]{3,31})\b")


def _parse_text(data) -> list[dict]:
    """Свободный текст: строка с телефоном (или @ником) — контакт; текст рядом — имя."""
    text = data if isinstance(data, str) else _decode(data)
    out = []
    for line in text.splitlines()[:MAX_ROWS * 2]:
        line = line.strip()
        if not line:
            continue
        phones = [norm_phone(m) for m in _PHONE_RE.findall(line)]
        phones = [p for p in phones if p]
        emails = _EMAIL_RE.findall(line)
        users = _AT_USER_RE.findall(line) if not emails else []
        if not phones and not emails and not users:
            continue
        name = _PHONE_RE.sub(" ", line)
        name = _EMAIL_RE.sub(" ", name)
        name = _AT_USER_RE.sub(" ", name)
        name = re.sub(r"[,;:\t|]+", " ", name)
        name = " ".join(name.split())
        rec = _blank_rec()
        rec["phones"] = list(dict.fromkeys(phones))
        rec["emails"] = list(dict.fromkeys(emails))
        rec["username"] = users[0] if users else ""
        if len(name.split()) > 4:
            # Длинный текст рядом с номером — описание, а не имя.
            rec["notes"], name = name, ""
        rec["display_name"] = name or ("@" + rec["username"] if rec["username"] else "")
        if name:
            bits = name.split()
            rec["last_name"] = bits[0] if len(bits) > 1 else ""
            rec["first_name"] = bits[1] if len(bits) > 1 else (bits[0] if bits else "")
        out.append(rec)
    return out


def _parse_one(filename: str, data: bytes) -> list[dict]:
    """Один файл (не архив) → записи."""
    name = (filename or "").lower()
    k = _dr.kind(filename, data)
    if k == "vcf" or b"BEGIN:VCARD" in data[:64].upper():
        rows = _parse_vcard(data)
        if rows:
            return rows
    if k == "text":
        text = _decode(data)
        head = text[:4096]
        if name.endswith((".csv", ".tsv")):
            rows = _parse_table(_dr.csv_rows(text))
            if rows:
                return rows
        elif "\t" in head or ";" in head or not name.endswith(".txt"):
            # .txt — это обычно свободный список «имя + номер» построчно, где
            # CSV-разбор склеил бы имя с номером в одну ячейку. Но таб/точка-с-
            # запятой означают настоящие колонки — тогда это таблица.
            rows = _parse_table(_dr.csv_rows(text))
            if rows and (("\t" in head or ";" in head) or any(
                    len(r) > 1 for r in _dr.csv_rows(head)[:5])):
                return rows
        return _parse_text(text)
    doc = _dr.read_document(filename, data)
    out: list[dict] = []
    for t in doc["tables"]:
        if k in ("json", "sqlite"):
            # Ключи json и столбцы sqlite — всегда заголовок; таблица без
            # узнаваемых полей (сообщения, служебное) — не база контактов.
            fields = set(_looks_like_header(t[0]).values()) if t else set()
            if not fields & {"phone", "username", "email", "first_name"}:
                continue
        out.extend(_parse_table(t))
    if not out and doc["text"]:
        out.extend(_parse_text(doc["text"]))
    return out


def parse_contacts(filename: str, data: bytes) -> list[dict]:
    """Разобрать файл базы контактов в список записей.

    Формат — по содержимому (см. document_reader.kind); архив раскрывается, и
    каждый файл в нём разбирается отдельно. Формат, который читать нечем
    (старый .xls), — `document_reader.Unsupported` с понятным владельцу
    текстом, но только если ничего другого в файле не нашлось.
    """
    out: list[dict] = []
    unsupported: Exception | None = None
    for member, blob in _dr.iter_documents(filename, data):
        try:
            out.extend(_parse_one(member, blob))
        except _dr.Unsupported as e:
            unsupported = e
        except Exception as e:
            if member == filename:
                raise
            log.debug("file_import: член архива %s: %s", member[:60], type(e).__name__)
        if len(out) >= MAX_ROWS:
            break
    if not out and unsupported is not None:
        raise unsupported
    return out[:MAX_ROWS]


async def import_contacts(pool, owner_id: int, rows: list[dict], source: str = "файл") -> dict:
    """Положить записи в хранилище. Дедуп по телефону: совпал — слияние (поля
    дополняются, телефоны/почты/адреса объединяются), иначе — новая запись.
    Возвращает {created, updated, total, skipped}.

    Пачкой и в одной транзакции: поштучно файл в 10 000 строк шёл ~40 с
    (поиск по телефону + запись на строку, и каждый поиск ещё листал
    растущий хвост GIN-индекса). Не прошла пачка — откат и прежний
    поштучный путь, у которого битая строка пропускается, а не роняет файл.
    """
    try:
        if hasattr(pool, "acquire"):
            async with pool.acquire() as conn:
                async with conn.transaction():
                    return await _import_batched(conn, owner_id, rows, source)
        async with pool.transaction():  # уже соединение
            return await _import_batched(pool, owner_id, rows, source)
    except Exception as e:
        log.warning("file_import: пачка не прошла owner=%s, поштучно: %s",
                    owner_id, type(e).__name__)
    return await _import_one_by_one(pool, owner_id, rows, source)


# Поиск уже лежащих контактов по телефонам файла — ОДИН проход по контактам
# владельца. Прежний `phones ?| $2::text[]` пачками по 5000 номеров Postgres
# исполнял перебором: каждая строка сверялась со всем массивом, и повторный
# импорт файла на 50 тыс. номеров стоял ~40 с на одном поиске (десять пачек по
# ~4 с). Здесь номера контакта разворачиваются и сверяются с массивом через
# хеш: 0,03 с на ту же пачку. Строка, где phones не массив (старые данные),
# просто не совпадает, а не роняет весь импорт.
_LOOKUP_SQL = """
    SELECT u.id, u.phones, u.emails, u.addresses, u.first_name, u.last_name,
           u.patronymic, u.display_name, u.company, u.notes, u.tags, u.username
      FROM unified_contacts u
     WHERE u.owner_id = $1
       AND (CASE WHEN jsonb_typeof(u.phones) = 'array' THEN EXISTS (
               SELECT 1 FROM jsonb_array_elements_text(u.phones) AS ph(p)
                WHERE ph.p = ANY($2::text[]))
           ELSE FALSE END
            OR lower(u.username) = ANY($3::text[]))
     ORDER BY u.created_at, u.id"""


def _jlist(v):
    if isinstance(v, list):
        return v
    try:
        return json.loads(v) if v else []
    except (ValueError, TypeError):
        return []


def _absorb(state: dict, rec: dict, tag: str) -> None:
    """То же, что UPDATE в `_merge`, но над записью в памяти."""
    for f in ("first_name", "last_name", "patronymic", "display_name", "company",
              "username"):
        if not state.get(f):  # COALESCE(NULLIF(f,''), новое)
            state[f] = rec.get(f) or None
    note = ("%s %s" % (state.get("notes") or "", rec.get("notes") or "")).strip(" ")
    state["notes"] = note or None  # NULLIF(TRIM(CONCAT(notes, ' ', новое)), '')
    state["phones"] = _union(state["phones"], rec.get("phones"))
    state["emails"] = _union(state["emails"], rec.get("emails"))
    state["addresses"] = _union(state["addresses"], rec.get("addresses"))
    state["tags"] = _union(state["tags"], [tag, "импорт"])


def _plan_import(existing, rows: list[dict], tag: str) -> tuple:
    """Чистая часть импорта: что вставить, что обновить, что посчитать.

    Идёт в потоке: на файле в 50 тыс. строк это около секунды питона, и на
    цикле событий она останавливала весь процесс — бот, мини-апп, операции.
    """
    created = updated = skipped = 0
    by_phone: dict[str, dict] = {}
    # Повтор по нику — тоже слияние: база из одних @ников (телефонов нет)
    # иначе удваивалась на каждом повторном импорте.
    by_user: dict[str, dict] = {}
    for r in existing:
        st = {k: r[k] for k in ("first_name", "last_name", "patronymic",
                                "display_name", "company", "notes", "username")}
        st.update(id=r["id"], new=False, phones=_jlist(r["phones"]),
                  emails=_jlist(r["emails"]), addresses=_jlist(r["addresses"]),
                  tags=list(r["tags"] or []))
        for ph in st["phones"]:
            by_phone.setdefault(ph, st)
        if st["username"]:
            by_user.setdefault(st["username"].lower(), st)
    touched: dict[int, dict] = {}
    fresh: list[dict] = []
    for rec in rows:
        phones = [p for p in rec.get("phones", []) if p]
        user = (rec.get("username") or "").lower()
        if not phones and not (rec.get("display_name") or rec.get("emails") or user):
            skipped += 1
            continue
        target = next((by_phone[p] for p in phones if p in by_phone), None)
        if target is None and user:
            target = by_user.get(user)
        if target is not None:
            _absorb(target, rec, tag)
            if not target["new"]:
                touched[id(target)] = target
            updated += 1
        else:
            target = {"id": str(uuid.uuid4()), "new": True,
                      "first_name": rec.get("first_name") or None,
                      "last_name": rec.get("last_name") or None,
                      "patronymic": rec.get("patronymic") or None,
                      "display_name": rec.get("display_name") or None,
                      "company": rec.get("company") or None,
                      "username": rec.get("username") or None,
                      "notes": rec.get("notes") or "",
                      "phones": list(rec.get("phones", [])),
                      "emails": list(rec.get("emails", [])),
                      "addresses": list(rec.get("addresses", [])),
                      "tags": [tag, "импорт"]}
            fresh.append(target)
            created += 1
        # Слитые номера тоже ищутся: следующая строка файла с любым из них
        # найдёт этот контакт, как находила его в базе поштучная версия.
        for ph in target["phones"]:
            by_phone.setdefault(ph, target)
        if target.get("username"):
            by_user.setdefault(target["username"].lower(), target)
    insert_args = [
        (t["id"], t["first_name"], t["last_name"], t["patronymic"],
         t["display_name"], json.dumps(t["phones"]), json.dumps(t["emails"]),
         json.dumps(t["addresses"]), t["company"], t["notes"], t["tags"],
         t["username"])
        for t in fresh]
    update_args = [
        (t["id"], t["first_name"], t["last_name"], t["patronymic"],
         t["display_name"], t["company"], t["notes"], json.dumps(t["phones"]),
         json.dumps(t["emails"]), json.dumps(t["addresses"]), t["tags"],
         t["username"])
        for t in touched.values()]
    return insert_args, update_args, created, updated, skipped


async def _import_batched(conn, owner_id: int, rows: list[dict], source: str) -> dict:
    tag = source[:40]
    wanted = sorted({p for rec in rows for p in rec.get("phones", []) if p})
    users = sorted({(rec.get("username") or "").lower() for rec in rows} - {""})
    existing = (await conn.fetch(_LOOKUP_SQL, owner_id, wanted, users)
                if wanted or users else [])
    insert_args, update_args, created, updated, skipped = await asyncio.to_thread(
        _plan_import, existing, rows, tag)
    if insert_args:
        await conn.executemany(
            "INSERT INTO unified_contacts (id, owner_id, first_name, last_name, "
            "patronymic, display_name, phones, emails, addresses, company, notes, "
            "tags, username, persona_type) VALUES "
            "($1,$13,$2,$3,$4,$5,$6::jsonb,$7::jsonb,$8::jsonb,$9,$10,$11,$12,'imported')",
            [a + (owner_id,) for a in insert_args])
    if update_args:
        await conn.executemany(
            "UPDATE unified_contacts SET first_name=$2, last_name=$3, patronymic=$4, "
            "display_name=$5, company=$6, notes=$7, phones=$8::jsonb, emails=$9::jsonb, "
            "addresses=$10::jsonb, tags=$11, username=$12, updated_at=NOW() "
            "WHERE id=$1 AND owner_id=$13",
            [a + (owner_id,) for a in update_args])
    return {"created": created, "updated": updated,
            "total": len(rows), "skipped": skipped}


async def _import_one_by_one(pool, owner_id: int, rows: list[dict], source: str) -> dict:
    created = updated = skipped = 0
    tag = source[:40]
    for rec in rows:
        phones = [p for p in rec.get("phones", []) if p]
        user = rec.get("username") or ""
        if not phones and not (rec.get("display_name") or rec.get("emails") or user):
            skipped += 1
            continue
        existing = None
        if phones or user:
            try:
                existing = await pool.fetchrow(
                    "SELECT id, phones, emails, addresses, first_name, last_name, "
                    "patronymic, display_name, company, notes, tags "
                    "FROM unified_contacts WHERE owner_id=$1 AND "
                    "(phones ?| $2::text[] OR lower(username) = lower(NULLIF($3, ''))) "
                    "ORDER BY created_at, id LIMIT 1",
                    owner_id, phones, user)
            except Exception as e:
                log.debug("file_import: lookup: %s", e)
        try:
            if existing:
                await _merge(pool, owner_id, existing, rec, tag)
                updated += 1
            else:
                await _insert(pool, owner_id, rec, tag)
                created += 1
        except Exception as e:
            log.warning("file_import: запись контакта owner=%s: %s", owner_id, e)
            skipped += 1
    return {"created": created, "updated": updated,
            "total": len(rows), "skipped": skipped}


def _union(old, new):
    out = list(old or [])
    for x in (new or []):
        if x not in out:
            out.append(x)
    return out


async def _insert(pool, owner_id, rec, tag):
    await pool.execute(
        "INSERT INTO unified_contacts (id, owner_id, first_name, last_name, "
        "patronymic, display_name, phones, emails, addresses, company, notes, "
        "tags, username, persona_type) VALUES "
        "($1,$2,$3,$4,$5,$6,$7::jsonb,$8::jsonb,$9::jsonb,$10,$11,$12,$13,'imported')",
        str(uuid.uuid4()), owner_id, rec.get("first_name") or None,
        rec.get("last_name") or None, rec.get("patronymic") or None,
        rec.get("display_name") or None, json.dumps(rec.get("phones", [])),
        json.dumps(rec.get("emails", [])), json.dumps(rec.get("addresses", [])),
        rec.get("company") or None, rec.get("notes") or "", [tag, "импорт"],
        rec.get("username") or None)


async def _merge(pool, owner_id, existing, rec, tag):
    def _parse(v):
        if isinstance(v, list):
            return v
        try:
            return json.loads(v) if v else []
        except (ValueError, TypeError):
            return []
    phones = _union(_parse(existing["phones"]), rec.get("phones"))
    emails = _union(_parse(existing["emails"]), rec.get("emails"))
    addrs = _union(_parse(existing["addresses"]), rec.get("addresses"))
    tags = _union(list(existing["tags"] or []), [tag, "импорт"])
    await pool.execute(
        "UPDATE unified_contacts SET "
        "first_name=COALESCE(NULLIF(first_name,''), $3), "
        "last_name=COALESCE(NULLIF(last_name,''), $4), "
        "patronymic=COALESCE(NULLIF(patronymic,''), $5), "
        "display_name=COALESCE(NULLIF(display_name,''), $6), "
        "company=COALESCE(NULLIF(company,''), $7), "
        "username=COALESCE(NULLIF(username,''), $13), "
        "notes=NULLIF(TRIM(CONCAT(notes, ' ', $8::text)), ''), "
        "phones=$9::jsonb, emails=$10::jsonb, addresses=$11::jsonb, "
        "tags=$12, updated_at=NOW() WHERE id=$1 AND owner_id=$2",
        existing["id"], owner_id, rec.get("first_name") or None,
        rec.get("last_name") or None, rec.get("patronymic") or None,
        rec.get("display_name") or None, rec.get("company") or None,
        rec.get("notes") or "", json.dumps(phones), json.dumps(emails),
        json.dumps(addrs), tags, rec.get("username") or None)
