"""Чтение документов, которые владелец присылает как базу: один разбор на всех.

Импорт контактов и инвайт из файла раньше читали файл каждый своим кодом и
только по расширению: Excel — один активный лист, CSV — только UTF-8, а
выгрузку Google Контактов с мусорным байтом перед заголовком, таблицу
OpenOffice, документ Word, PDF, выгрузку Telegram в JSON, страницу HTML и
архив с базой внутри не понимал ни один. И одна ошибка была общей и тихой:
номер телефона Excel хранит ЧИСЛОМ, `str(79090460428.0)` — это
«79090460428.0», а после выкидывания не-цифр — 790904604280, то есть чужой
номер с лишним нулём.

Здесь формат определяется по содержимому (подпись файла), а расширение — только
подсказка. Наружу отдаётся одно и то же: список таблиц (строки ячеек-строк) и
плоский текст. Чистые функции без сети и базы; файлы — недоверенные данные,
код из них не исполняется (sqlite открывается только на чтение, html — без
скриптов, архив — с пределами на число и размер файлов).
"""
from __future__ import annotations

import csv
import datetime as _dt
import html as _html
import io
import json
import logging
import os
import re
import sqlite3
import tempfile
import zipfile
from xml.etree import ElementTree as ET

log = logging.getLogger(__name__)

# Пределы на архив: защита памяти от «бомбы» и от архива сайта на тысячи файлов.
ZIP_MAX_MEMBERS = 200
ZIP_MAX_TOTAL = 60 * 1024 * 1024
# Что в архиве заведомо не база: оформление, код и картинки сайта.
_ZIP_SKIP = (".css", ".js", ".mjs", ".map", ".png", ".jpg", ".jpeg", ".gif",
             ".svg", ".webp", ".ico", ".woff", ".woff2", ".ttf", ".eot",
             ".otf", ".mp4", ".mp3", ".webm", ".avif", ".bmp", ".scss", ".less")
MAX_TABLE_ROWS = 200_000


_ZIP_CHUNK = 64 * 1024


def _zip_container_guard(data: bytes) -> None:
    """Офисный файл (xlsx/docx/ods/odt) — тоже zip, и тоже может быть «бомбой».

    Предел ZIP_MAX_TOTAL раньше действовал только на архивы (iter_documents), а
    content.xml таблицы ODS/ODT читался целиком без проверки, docx/xlsx
    отдавались библиотекам как есть. Несколько сотен килобайт нулей, сжатых в
    content.xml на гигабайты, раздували память процесса бота до падения — и
    это файл, который присылает любой владелец.

    ЗАГОЛОВКАМ НЕ ВЕРИМ. Сумма объявленных размеров проверяется первой, но
    заниженный заголовок её обходит: zipfile.read() распаковывает член целиком
    одним вызовом и только потом обрезает до объявленного размера (проверено:
    заголовок «100 байт» — 22 МБ в памяти). Поэтому каждый член ещё и
    распаковывается здесь кусками по 64 КБ — память ограничена куском, а
    подменённый размер даёт ошибку контрольной суммы ДО того, как файл увидят
    openpyxl/python-docx.
    """
    too_big = Unsupported(
        f"документ в распакованном виде больше {ZIP_MAX_TOTAL // (1024 * 1024)} МБ — "
        "разделите его на части или сохраните как .csv")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        infos = z.infolist()
        if len(infos) > ZIP_MAX_MEMBERS * 50:
            raise Unsupported("в документе слишком много внутренних частей — "
                              "похоже на повреждённый или подменённый файл")
        if sum(i.file_size for i in infos) > ZIP_MAX_TOTAL:
            raise too_big
        total = 0
        try:
            for info in infos:
                with z.open(info) as fh:
                    while chunk := fh.read(_ZIP_CHUNK):
                        total += len(chunk)
                        if total > ZIP_MAX_TOTAL:
                            raise too_big
        except (zipfile.BadZipFile, EOFError, OSError, NotImplementedError, RuntimeError):
            raise Unsupported("документ повреждён или подменён — "
                              "откройте его и сохраните заново") from None


def _read_member(z: zipfile.ZipFile, name: "str | zipfile.ZipInfo", limit: int | None = None) -> bytes:
    """Член архива не больше limit байт — по факту распаковки, а не по заголовку."""
    limit = ZIP_MAX_TOTAL if limit is None else limit
    parts: list[bytes] = []
    total = 0
    with z.open(name) as fh:
        while chunk := fh.read(_ZIP_CHUNK):
            total += len(chunk)
            if total > limit:
                raise Unsupported(
                    f"документ в распакованном виде больше {limit // (1024 * 1024)} МБ — "
                    "разделите его на части или сохраните как .csv")
            parts.append(chunk)
    return b"".join(parts)


def cell_text(v) -> str:
    """Значение ячейки → строка без артефактов типа.

    Целое число, которое Excel хранит как float (так лежат телефоны), — без
    «.0»; дата — ISO-датой; пусто — пустая строка.
    """
    if v is None:
        return ""
    if isinstance(v, bool):
        return "да" if v else "нет"
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return ""
        if v.is_integer():
            return str(int(v))
        return repr(v)
    if isinstance(v, int):
        return str(v)
    if isinstance(v, _dt.datetime):
        if v.hour == v.minute == v.second == 0:
            return v.date().isoformat()
        return v.isoformat(sep=" ", timespec="minutes")
    if isinstance(v, (_dt.date, _dt.time)):
        return v.isoformat()
    return str(v).strip()


def decode_text(data: bytes) -> str:
    """Байты текста → строка: BOM, UTF-16 без BOM, UTF-8, cp1251."""
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", "replace")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", "replace")
    head = data[:4000]
    if head and head.count(b"\x00") * 4 > len(head):
        # UTF-16 без BOM (так сохраняет «Юникод-текст» Excel): нули через байт.
        even = head[0::2].count(b"\x00")
        odd = head[1::2].count(b"\x00")
        try:
            return data.decode("utf-16-be" if even > odd else "utf-16-le")
        except UnicodeDecodeError:
            pass
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    try:
        return data.decode("cp1251")
    except UnicodeDecodeError:
        return data.decode("utf-8", "replace")


def kind(filename: str, data: bytes) -> str:
    """Формат по содержимому: xlsx, ods, docx, xls, pdf, sqlite, zip, json,
    html, vcf, rtf или text. Расширение решает только там, где подписи нет."""
    name = (filename or "").lower()
    if data.startswith(b"PK"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                names = set(z.namelist())
                if "xl/workbook.xml" in names:
                    return "xlsx"
                if "word/document.xml" in names:
                    return "docx"
                if "mimetype" in names:
                    with z.open("mimetype") as fh:
                        mt = fh.read(100)
                    if b"opendocument.spreadsheet" in mt:
                        return "ods"
                    if b"opendocument.text" in mt:
                        return "odt"
        except (zipfile.BadZipFile, KeyError, OSError, ValueError):
            return "text"
        return "zip"
    if data.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return "xls"
    if data.startswith(b"%PDF"):
        return "pdf"
    if data.startswith(b"SQLite format 3\x00"):
        return "sqlite"
    if data.startswith(b"{\\rtf"):
        return "rtf"
    head = decode_text(data[:4096]).lstrip("\ufeff \t\r\n").lower()
    if head.startswith("begin:vcard") or name.endswith(".vcf"):
        return "vcf"
    if head.startswith(("{", "[")) and (name.endswith(".json") or _is_json(data)):
        return "json"
    if head.startswith(("<!doctype html", "<html")) or name.endswith((".htm", ".html")) \
            or ("<table" in head and "</" in head):
        return "html"
    return "text"


def _is_json(data: bytes) -> bool:
    try:
        json.loads(decode_text(data))
        return True
    except (ValueError, RecursionError):
        return False


# ── таблицы ─────────────────────────────────────────────────────────────────

def _xlsx_tables(data: bytes) -> list[list[list[str]]]:
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    out = []
    try:
        for ws in wb.worksheets:
            rows = []
            for row in ws.iter_rows(values_only=True):
                rows.append([cell_text(c) for c in row])
                if len(rows) >= MAX_TABLE_ROWS:
                    break
            out.append(rows)
    finally:
        try:
            wb.close()
        except Exception:
            pass
    return out


_ODS = {
    "table": "urn:oasis:names:tc:opendocument:xmlns:table:1.0",
    "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
    "office": "urn:oasis:names:tc:opendocument:xmlns:office:1.0",
}


def _odf_xml(raw: bytes):
    """content.xml документа ODF без объявлений DTD.

    В настоящем ODF их не бывает. Сущности DTD — путь «billion laughs»: защита
    expat зависит от его версии (на CPython 3.12.16 в CI разбор успевал занять
    34 МБ), поэтому такой документ отвергаем до разбора, сами."""
    head = raw
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        head = raw.decode("utf-16", "replace").encode("utf-8", "replace")
    if b"<!DOCTYPE" in head or b"<!ENTITY" in head:
        raise ET.ParseError("DTD в content.xml документа ODF")
    return ET.fromstring(raw)


def _ods_tables(data: bytes) -> list[list[list[str]]]:
    """OpenOffice/LibreOffice-таблица без сторонней библиотеки: content.xml."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        root = _odf_xml(_read_member(z, "content.xml"))
    t, tx, of = ("{%s}" % _ODS[k] for k in ("table", "text", "office"))
    out = []
    for table in root.iter(t + "table"):
        rows: list[list[str]] = []
        for row in table.iter(t + "table-row"):
            rep_rows = min(int(row.get(t + "number-rows-repeated", "1") or 1), 1000)
            cells: list[str] = []
            for cell in row:
                if cell.tag not in (t + "table-cell", t + "covered-table-cell"):
                    continue
                rep = min(int(cell.get(t + "number-columns-repeated", "1") or 1), 200)
                vtype = cell.get(of + "value-type")
                if vtype in ("float", "currency", "percentage"):
                    raw = cell.get(of + "value")
                    try:
                        val = cell_text(float(raw)) if raw is not None else ""
                    except ValueError:
                        val = raw or ""
                elif vtype == "date":
                    val = (cell.get(of + "date-value") or "")[:10]
                else:
                    val = "\n".join("".join(p.itertext()) for p in cell.iter(tx + "p"))
                cells.extend([val.strip()] * rep)
            while cells and not cells[-1]:
                cells.pop()
            if not cells:
                continue  # хвост пустых строк в ods бывает на миллион повторов
            rows.extend([cells] * rep_rows)
            if len(rows) >= MAX_TABLE_ROWS:
                break
        out.append(rows)
    return out


def _sniff_delim(text: str) -> str:
    lines = [ln for ln in text[:8192].splitlines() if ln.strip()][:20]
    best, best_score = ",", -1
    for d in (";", "\t", ",", "|"):
        counts = [ln.count(d) for ln in lines]
        if not counts or max(counts) == 0:
            continue
        # Настоящий разделитель стоит в каждой строке примерно одинаково.
        score = sum(1 for c in counts if c == counts[0]) * 10 + min(counts)
        if score > best_score:
            best, best_score = d, score
    return best


def csv_rows(text: str) -> list[list[str]]:
    delim = _sniff_delim(text)
    try:
        rows = [list(r) for r in csv.reader(io.StringIO(text), delimiter=delim)]
    except csv.Error:
        rows = [ln.split(delim) for ln in text.splitlines()]
    return [[c.strip() for c in r] for r in rows[:MAX_TABLE_ROWS]]


class _HTMLTables:
    """Ячейки <table> и видимый текст страницы, без <script>/<style>."""

    def __init__(self, text: str):
        from html.parser import HTMLParser

        outer = self
        self.tables: list[list[list[str]]] = []
        self.text: list[str] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None
        self._skip = 0

        class P(HTMLParser):
            def handle_starttag(self, tag, attrs):
                if tag in ("script", "style", "noscript", "template", "svg"):
                    outer._skip += 1
                elif tag == "table":
                    outer.tables.append([])
                elif tag == "tr" and outer.tables:
                    outer._row = []
                elif tag in ("td", "th") and outer._row is not None:
                    outer._cell = []
                elif tag in ("br", "p", "div", "li", "tr", "h1", "h2", "h3", "h4"):
                    outer.text.append("\n")
                if tag == "a":
                    href = dict(attrs).get("href") or ""
                    if href.startswith(("tel:", "mailto:")) or "t.me/" in href:
                        piece = href.split(":", 1)[1] if href.startswith(("tel:", "mailto:")) else href
                        outer.text.append(" %s " % piece)

            def handle_endtag(self, tag):
                if tag in ("script", "style", "noscript", "template", "svg"):
                    outer._skip = max(0, outer._skip - 1)
                elif tag in ("td", "th") and outer._cell is not None:
                    if outer._row is not None:
                        outer._row.append(" ".join("".join(outer._cell).split()))
                    outer._cell = None
                elif tag == "tr" and outer._row is not None:
                    if outer.tables:
                        outer.tables[-1].append(outer._row)
                    outer._row = None
                    outer.text.append("\n")

            def handle_data(self, d):
                if outer._skip:
                    return
                if outer._cell is not None:
                    outer._cell.append(d)
                outer.text.append(d)

        p = P(convert_charrefs=True)
        try:
            p.feed(text)
            p.close()
        except Exception as e:  # битая разметка — берём, что успели
            log.debug("document_reader: html: %s", e)


def _json_tables(obj) -> tuple[list[list[list[str]]], list[str]]:
    """JSON → таблицы из списков объектов (ключи — заголовок) + все строки.

    Выгрузка Telegram (result.json) кладёт контакты в contacts.list, а
    участников — в списки сообщений; любой список словарей здесь — таблица.
    """
    tables: list[list[list[str]]] = []
    flat: list[str] = []

    def walk(x, depth=0):
        if depth > 12:
            return
        if isinstance(x, dict):
            for v in x.values():
                walk(v, depth + 1)
        elif isinstance(x, list):
            dicts = [e for e in x if isinstance(e, dict)]
            if dicts and len(dicts) >= len(x) / 2:
                keys: list[str] = []
                for d in dicts[:500]:
                    for k, v in d.items():
                        if k not in keys and not isinstance(v, (dict, list)):
                            keys.append(k)
                if keys:
                    rows = [list(keys)]
                    for d in dicts[:MAX_TABLE_ROWS]:
                        rows.append([cell_text(d.get(k)) if not isinstance(
                            d.get(k), (dict, list)) else "" for k in keys])
                    tables.append(rows)
            for e in x:
                walk(e, depth + 1)
        elif x is not None:
            s = cell_text(x)
            if s:
                flat.append(s)

    walk(obj)
    return tables, flat


def _sqlite_tables(data: bytes) -> list[list[list[str]]]:
    fd, path = tempfile.mkstemp(suffix=".db")
    out = []
    try:
        os.write(fd, data)
        os.close(fd)
        from services.sqlite_untrusted import open_untrusted
        con = open_untrusted(path)
        budget = ZIP_MAX_TOTAL
        try:
            cur = con.cursor()
            cur.execute("SELECT name FROM sqlite_master WHERE type='table' "
                        "AND name NOT LIKE 'sqlite_%'")
            for (t,) in cur.fetchall():
                if budget <= 0:
                    break
                try:
                    cur.execute('SELECT * FROM "%s" LIMIT %d' % (
                        str(t).replace('"', '""'), MAX_TABLE_ROWS))
                    head = [d[0] for d in cur.description or []]
                    rows = [head]
                    # Общий объём прочитанного — тот же предел, что у архива:
                    # таблица-«бомба» из многих строк по мегабайту иначе
                    # набирала бы гигабайты в памяти списком.
                    for batch in iter(lambda: cur.fetchmany(1000), []):
                        for raw in batch:
                            budget -= sum(len(v) if isinstance(v, (str, bytes)) else 8
                                          for v in raw)
                            rows.append([cell_text(v) for v in raw])
                        if budget <= 0:
                            break
                    out.append(rows)
                except sqlite3.Error:
                    continue
        finally:
            con.close()
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    return out


def _docx(data: bytes) -> tuple[list[list[list[str]]], str]:
    import docx  # python-docx
    d = docx.Document(io.BytesIO(data))
    tables = [[[c.text.strip() for c in r.cells] for r in t.rows] for t in d.tables]
    text = "\n".join(p.text for p in d.paragraphs)
    return tables, text


def _odt_text(data: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        root = _odf_xml(_read_member(z, "content.xml"))
    tx = "{%s}" % _ODS["text"]
    return "\n".join("".join(p.itertext()) for p in root.iter()
                     if p.tag in (tx + "p", tx + "h"))


def _pdf_text(data: bytes) -> str:
    from pypdf import PdfReader
    r = PdfReader(io.BytesIO(data))
    out = []
    for page in r.pages[:500]:
        try:
            out.append(page.extract_text() or "")
        except Exception as e:
            log.debug("document_reader: pdf page: %s", e)
    return "\n".join(out)


def _rtf_text(text: str) -> str:
    text = re.sub(r"\\'([0-9a-fA-F]{2})",
                  lambda m: bytes([int(m.group(1), 16)]).decode("cp1251", "replace"), text)
    text = re.sub(r"\\(par|line)\b ?", "\n", text)
    text = re.sub(r"\\[a-zA-Z]+-?\d* ?|[{}]", "", text)
    return text


class Unsupported(ValueError):
    """Формат распознан, но читать его нечем (сообщение — для владельца)."""


def read_document(filename: str, data: bytes) -> dict:
    """Один файл → {"kind", "tables": [[[str]]], "text": str}.

    tables — то, что имеет строки и колонки (листы, csv, таблицы html/docx,
    списки объектов json, таблицы sqlite); text — плоский текст всего
    остального. Архив здесь не раскрывается — для этого iter_documents.
    """
    k = kind(filename, data)
    tables: list[list[list[str]]] = []
    text = ""
    if k in ("xlsx", "docx", "ods", "odt"):
        _zip_container_guard(data)
    if k in ("ods", "odt"):
        try:
            if k == "ods":
                tables = _ods_tables(data)
            else:
                text = _odt_text(data)
        except ET.ParseError:
            # В том числе сущности DTD, раздувающие разметку («billion laughs»):
            # _odf_xml отвергает их до разбора, владельцу — понятная причина.
            raise Unsupported("документ повреждён или подменён: его разметка не читается") from None
    elif k == "xlsx":
        tables = _xlsx_tables(data)
    elif k == "xls":
        raise Unsupported(
            "старый формат Excel (.xls) пока не читается — сохраните таблицу "
            "как .xlsx или .csv и пришлите снова")
    elif k == "docx":
        tables, text = _docx(data)
    elif k == "pdf":
        text = _pdf_text(data)
    elif k == "sqlite":
        tables = _sqlite_tables(data)
    elif k == "json":
        tables, flat = _json_tables(json.loads(decode_text(data)))
        text = "\n".join(flat)
    elif k == "html":
        h = _HTMLTables(decode_text(data))
        tables = [t for t in h.tables if t]
        text = _html.unescape("".join(h.text))
    elif k == "rtf":
        text = _rtf_text(decode_text(data))
    else:  # text / vcf — разбор строк делает потребитель
        text = decode_text(data)
    return {"kind": k, "tables": tables, "text": text}


def iter_documents(filename: str, data: bytes):
    """(имя, байты) каждого файла: сам файл или содержимое архива.

    В архиве пропускаются оформление/код/картинки сайта и вложенные архивы
    глубже одного уровня; общий объём и число файлов ограничены.
    """
    if kind(filename, data) != "zip":
        yield filename, data
        return
    total = 0
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        infos = [i for i in z.infolist() if not i.is_dir()]
        for info in infos[:ZIP_MAX_MEMBERS]:
            low = info.filename.lower()
            base = low.rsplit("/", 1)[-1]
            if base.startswith(".") or "__macosx/" in low or low.endswith(_ZIP_SKIP):
                continue
            if info.file_size > ZIP_MAX_TOTAL or total + info.file_size > ZIP_MAX_TOTAL:
                continue
            try:
                # Не z.read(): он распаковывает член целиком и лишь потом
                # обрезает по заголовку, а заголовок может лгать.
                blob = _read_member(z, info, ZIP_MAX_TOTAL - total)
            except Unsupported:
                continue  # распаковка больше оставшегося предела
            except (zipfile.BadZipFile, RuntimeError, OSError, NotImplementedError, EOFError):
                continue  # зашифрованный или битый член архива
            total += len(blob)
            if kind(info.filename, blob) == "zip":
                continue
            yield info.filename, blob
