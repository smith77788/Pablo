"""Офисный документ-«бомба» не раздувает память процесса.

Владелец присылает таблицу или документ (контакты, списки для инвайта,
согласия). xlsx/docx/ods/odt — это zip. До 16.12.2026 предел распакованного
объёма (ZIP_MAX_TOTAL) действовал только для архивов, а content.xml ODS/ODT
читался целиком: файл в сотни килобайт распаковывался в гигабайты прямо в
памяти бота. Здесь — настоящие сжатые файлы с огромным распакованным
содержимым (предел для скорости уменьшен), а не заглушки чтения.
"""
from __future__ import annotations

import io
import tracemalloc
import zipfile

import pytest

from services import document_reader as dr

_LIMIT = 1024 * 1024  # 1 МБ вместо 60 МБ — тот же код, быстрый тест
_BOMB = 8 * _LIMIT


def _zip(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, payload in members.items():
            z.writestr(name, payload)
    return buf.getvalue()


def _ods(content: bytes, mimetype: bytes = b"application/vnd.oasis.opendocument.spreadsheet") -> bytes:
    return _zip({"mimetype": mimetype, "content.xml": content})


@pytest.fixture(autouse=True)
def small_limit(monkeypatch):
    monkeypatch.setattr(dr, "ZIP_MAX_TOTAL", _LIMIT)


def _bomb_xml() -> bytes:
    return b'<?xml version="1.0"?><a>' + b" " * _BOMB + b"</a>"


@pytest.mark.parametrize("mimetype", [b"application/vnd.oasis.opendocument.spreadsheet",
                                      b"application/vnd.oasis.opendocument.text"])
def test_opendocument_bomb_is_refused_without_inflating(mimetype):
    data = _ods(_bomb_xml(), mimetype)
    assert len(data) < _LIMIT // 10, "сжатый файл должен быть маленьким, иначе это не бомба"
    tracemalloc.start()
    try:
        with pytest.raises(dr.Unsupported, match="МБ"):
            dr.read_document("x.ods", data)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < _BOMB // 2, f"распаковано в память {peak} байт — предел не сработал"


@pytest.mark.parametrize("marker", ["xl/workbook.xml", "word/document.xml"])
def test_ooxml_bomb_is_refused_before_the_library_reads_it(marker):
    data = _zip({marker: b"<x/>", "huge.xml": b"\0" * _BOMB})
    with pytest.raises(dr.Unsupported, match="МБ"):
        dr.read_document("x.bin", data)


def test_lying_header_cannot_smuggle_more_than_declared():
    """Заголовок занижает размер — распаковки всё равно нет, файл отклонён.

    zipfile.read() распаковывает член целиком и только потом обрезает до
    объявленного размера, так что одной проверки заголовков мало."""
    data = bytearray(_ods(_bomb_xml()))
    with zipfile.ZipFile(io.BytesIO(bytes(data))) as z:
        info = z.getinfo("content.xml")
    # Поправить file_size в центральном каталоге: занизить до 100 байт.
    idx = 0
    while True:
        idx = data.find(b"PK\x01\x02", idx)
        assert idx >= 0
        name_len = int.from_bytes(data[idx + 28:idx + 30], "little")
        if bytes(data[idx + 46:idx + 46 + name_len]) == b"content.xml":
            break
        idx += 4
    assert int.from_bytes(data[idx + 24:idx + 28], "little") == info.file_size
    data[idx + 24:idx + 28] = (100).to_bytes(4, "little")
    tracemalloc.start()
    try:
        with pytest.raises(dr.Unsupported, match="повреждён"):
            dr.read_document("x.ods", bytes(data))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < _BOMB // 2


def test_mimetype_bomb_does_not_inflate_on_detection():
    data = _zip({"mimetype": b"application/vnd.oasis.opendocument.spreadsheet" + b" " * _BOMB,
                 "content.xml": b"<a/>"})
    tracemalloc.start()
    try:
        dr.kind("x.ods", data)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < _BOMB // 2


def test_ordinary_ods_still_reads():
    ns = ('xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
          'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
          'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"')
    xml = (f'<office:document-content {ns}><office:body><office:spreadsheet>'
           '<table:table><table:table-row>'
           '<table:table-cell><text:p>@alice</text:p></table:table-cell>'
           '<table:table-cell><text:p>Алиса</text:p></table:table-cell>'
           '</table:table-row></table:table></office:spreadsheet></office:body>'
           '</office:document-content>').encode()
    doc = dr.read_document("x.ods", _ods(xml))
    assert doc["kind"] == "ods"
    assert doc["tables"] == [[["@alice", "Алиса"]]]


def test_archive_member_with_lying_header_is_skipped_without_inflating():
    """Тот же приём внутри обычного архива (iter_documents)."""
    data = bytearray(_zip({"list.csv": b"@alice\n", "bomb.txt": b" " * _BOMB}))
    idx = 0
    while True:
        idx = data.find(b"PK\x01\x02", idx)
        name_len = int.from_bytes(data[idx + 28:idx + 30], "little")
        if bytes(data[idx + 46:idx + 46 + name_len]) == b"bomb.txt":
            break
        idx += 4
    data[idx + 24:idx + 28] = (100).to_bytes(4, "little")
    tracemalloc.start()
    try:
        got = list(dr.iter_documents("x.zip", bytes(data)))
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert got == [("list.csv", b"@alice\n")]
    assert peak < _BOMB // 2


@pytest.mark.parametrize("mimetype", [
    b"application/vnd.oasis.opendocument.spreadsheet",
    b"application/vnd.oasis.opendocument.text",
])
def test_entity_expansion_bomb_is_a_clear_refusal(mimetype):
    """«Billion laughs»: 9 уровней сущностей DTD по 10 — миллиард символов из
    полукилобайта. Разбор обязан отказать сразу и понятной причиной, а не
    сбоем ParseError наверх и не гигабайтами памяти."""
    ents = '<!ENTITY a0 "xxxxxxxxxx">' + "".join(
        f'<!ENTITY a{i} "{("&a%d;" % (i - 1)) * 10}">' for i in range(1, 9))
    content = f'<?xml version="1.0"?><!DOCTYPE r [{ents}]><r>&a8;</r>'.encode()
    data = _ods(content, mimetype)
    name = "bomb.ods" if b"spreadsheet" in mimetype else "bomb.odt"
    tracemalloc.start()
    try:
        with pytest.raises(dr.Unsupported, match="разметка не читается"):
            dr.read_document(name, data)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 20 * 1024 * 1024


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_dtd_is_refused_before_the_xml_parser_runs(monkeypatch, encoding):
    """Защита expat от раздувания зависит от его версии: на CPython 3.12.16 в
    CI тот же «billion laughs» успевал занять 34 МБ. Объявления DTD в content.xml
    ODF не бывает, поэтому документ отвергается до разбора — парсер не зовётся."""
    calls: list = []
    real = dr.ET.fromstring

    def _spy(raw, *a, **k):
        calls.append(len(raw))
        return real(raw, *a, **k)
    monkeypatch.setattr(dr.ET, "fromstring", _spy)
    xml = ('<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "x">]><r>&a;</r>')
    raw = xml.encode(encoding)  # utf-16 — с меткой порядка байтов
    data = _ods(raw, b"application/vnd.oasis.opendocument.text")
    with pytest.raises(dr.Unsupported, match="разметка не читается"):
        dr.read_document("dtd.odt", data)
    assert calls == []
