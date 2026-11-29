"""Импорт базы и инвайт из файла читают документы так, как их присылают.

Жалоба владельца: «импорт баз не принимает все форматы документов, которые я
присылаю, и не умеет их правильно разбирать». Прогон его четырёх файлов
показал, что именно ломалось; здесь — те же формы на выдуманных данных:

* Excel хранит номер ЧИСЛОМ: `str(79090460428.0)` давал «+790904604280» —
  чужой номер с лишним нулём, и в контактах, и в инвайте.
* Выгрузка Google Контактов начинается с мусорного байта («ыFirst Name»), и
  заголовок не узнавался вовсе: даты и адреса ложились в имена, а в инвайт
  шли «@First», «@Name» из шапки. Колонки «Phone 1 - Label» брались телефоном.
* Таблица без заголовка [номер, @ник, имя]: ник терялся в заметках, а инвайт
  брал каждое латинское слово из описаний как ник.
* Читался один активный лист, заголовок искался только в первой строке,
  второй номер в ячейке пропадал, колонка «Telegram» считалась телефоном
  (начинается на «tel»), OpenOffice / Word / JSON / HTML / архив не читались.
"""
from __future__ import annotations

import io
import json
import zipfile

import pytest

from services import document_reader as dr
from services import invite_list_parser as ilp
from services.contacts_hub import file_import as fi
from services.mass_inviter_engine import split_invite_targets


def _xlsx(*sheets) -> bytes:
    from openpyxl import Workbook
    wb = Workbook()
    wb.remove(wb.active)
    for i, rows in enumerate(sheets):
        ws = wb.create_sheet("Лист%d" % (i + 1))
        for r in rows:
            ws.append(list(r))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _invite(filename, data):
    return split_invite_targets(ilp.extract_text(filename, data))


# ── Excel: номер числом ────────────────────────────────────────────────────

def test_excel_number_phone_keeps_its_digits():
    data = _xlsx([[79090460428.0, None, "Анна"], [89161234567, "@anna_k", "Ольга"]])
    rows = fi.parse_contacts("база.xlsx", data)
    phones = sorted(p for r in rows for p in r["phones"])
    assert phones == ["+79090460428", "+79161234567"], phones
    _, inv_phones = _invite("база.xlsx", data)
    assert sorted(inv_phones) == ["+79090460428", "+79161234567"], inv_phones


def test_cell_text_drops_float_artifacts():
    assert dr.cell_text(79090460428.0) == "79090460428"
    assert dr.cell_text(1.5) == "1.5"
    assert dr.cell_text(None) == ""
    import datetime
    assert dr.cell_text(datetime.datetime(2024, 3, 1)) == "2024-03-01"


# ── таблица без заголовка: номер, @ник, имя ────────────────────────────────

def test_headerless_sheet_keeps_username_and_invites_only_usernames():
    data = _xlsx([
        [None, "@sea_wolf", "👣Алексей Морской"],
        [None, "@kotik2009", "All about Sirius and the stars of the north"],
        [79990001122, None, "Super Sales Team description text here"],
    ])
    rows = fi.parse_contacts("t.xlsx", data)
    assert [r["username"] for r in rows[:2]] == ["sea_wolf", "kotik2009"]
    assert rows[0]["display_name"] == "👣Алексей Морской"
    refs, phones = _invite("t.xlsx", data)
    assert sorted(refs) == ["@kotik2009", "@sea_wolf"], refs
    assert phones == ["+79990001122"]


# ── выгрузка Google Контактов ──────────────────────────────────────────────

_GOOGLE_HEADER = (
    "First Name,Middle Name,Last Name,Phonetic First Name,Name Prefix,Nickname,"
    "Organization Name,Organization Title,Birthday,Notes,Labels,E-mail 1 - Label,"
    "E-mail 1 - Value,Phone 1 - Label,Phone 1 - Value,Phone 2 - Label,"
    "Phone 2 - Value,Address 1 - Label,Address 1 - Formatted,Address 1 - City")


def _google_csv() -> bytes:
    body = ("Иван,Петрович,Сидоров,,,,Рога и Копыта,Директор,1980-05-01,,* myContacts,"
            "Work,ivan@example.com,Mobile,+7 999 000-11-22 ::: 8 (912) 000-33-44,"
            "Home,+79990005566,Home,\"Москва, Тверская 1\",Москва\n"
            "Mike,,Smith,,,,,,,,* myContacts,,,Mobile,+1 415 555 0101,,,,,\n")
    # Тот самый мусорный байт перед заголовком.
    return "ы".encode() + (_GOOGLE_HEADER + "\n" + body).encode()


def test_google_contacts_export_maps_columns():
    rows = fi.parse_contacts("contacts.csv", _google_csv())
    assert len(rows) == 2
    ivan = rows[0]
    assert (ivan["first_name"], ivan["patronymic"], ivan["last_name"]) == (
        "Иван", "Петрович", "Сидоров")
    assert ivan["phones"] == ["+79990001122", "+79120003344", "+79990005566"]
    assert ivan["emails"] == ["ivan@example.com"]
    assert ivan["company"] == "Рога и Копыта"
    assert ivan["addresses"] == ["Москва, Тверская 1"]  # без дубля «Москва» из City
    for r in rows:
        blob = json.dumps(r, ensure_ascii=False)
        assert "Mobile" not in blob and "myContacts" not in blob, blob


def test_google_contacts_export_gives_no_header_words_to_invite():
    refs, phones = _invite("contacts.csv", _google_csv())
    assert refs == [], refs
    assert "+79990001122" in phones and "+14155550101" in phones


# ── заголовки: поиск ниже первой строки, «Telegram», все листы ─────────────

def test_header_found_below_a_title_row_and_on_every_sheet():
    data = _xlsx(
        [["Выгрузка клиентов за март"], [], ["ФИО", "Телефон", "Telegram"],
         ["Иванов Иван", "+79990000001", "@ivan_tg"]],
        [["Имя", "Номер"], ["Пётр", "89990000002"]],
    )
    rows = fi.parse_contacts("клиенты.xlsx", data)
    by_phone = {r["phones"][0]: r for r in rows}
    assert set(by_phone) == {"+79990000001", "+79990000002"}
    assert by_phone["+79990000001"]["username"] == "ivan_tg"
    assert by_phone["+79990000001"]["display_name"] == "Иванов Иван"
    assert not any(r["display_name"].startswith("Выгрузка") for r in rows)


def test_telegram_header_is_username_not_phone():
    assert fi._match_header("Telegram") == "username"
    assert fi._match_header("Контактный телефон") == "phone"
    assert fi._match_header("Phone 1 - Label") == "skip"


# ── другие форматы ─────────────────────────────────────────────────────────

def _ods(rows) -> bytes:
    cells = "".join(
        "<table:table-row>" + "".join(
            ('<table:table-cell office:value-type="float" office:value="%s"/>' % v)
            if isinstance(v, float) else
            ('<table:table-cell office:value-type="string"><text:p>%s</text:p>'
             '</table:table-cell>' % v) for v in r) + "</table:table-row>"
        for r in rows)
    content = (
        '<?xml version="1.0" encoding="UTF-8"?><office:document-content '
        'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
        'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
        'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0">'
        '<office:body><office:spreadsheet><table:table table:name="A">%s'
        '</table:table></office:spreadsheet></office:body></office:document-content>'
        % cells)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("mimetype", "application/vnd.oasis.opendocument.spreadsheet")
        z.writestr("content.xml", content)
    return buf.getvalue()


def test_openoffice_sheet():
    data = _ods([["Имя", "Телефон"], ["Анна", 79990000003.0]])
    rows = fi.parse_contacts("база.ods", data)
    assert [(r["first_name"], r["phones"]) for r in rows] == [("Анна", ["+79990000003"])]


def test_word_table_and_text():
    import docx
    d = docx.Document()
    d.add_paragraph("Список гостей: Олег +7 999 000-00-04")
    t = d.add_table(rows=2, cols=2)
    t.cell(0, 0).text, t.cell(0, 1).text = "Имя", "Телефон"
    t.cell(1, 0).text, t.cell(1, 1).text = "Вера", "+79990000005"
    buf = io.BytesIO()
    d.save(buf)
    rows = fi.parse_contacts("гости.docx", buf.getvalue())
    assert ("Вера", ["+79990000005"]) in [(r["first_name"], r["phones"]) for r in rows]
    _, phones = _invite("гости.docx", buf.getvalue())
    assert "+79990000005" in phones


def test_telegram_json_export_contacts():
    data = json.dumps({"contacts": {"about": "x", "list": [
        {"first_name": "Lena", "last_name": "K", "phone_number": "+79990000006",
         "date": "2023-01-01T10:00:00"}]},
        "chats": {"list": [{"name": "Чат", "messages": [
            {"id": 1, "type": "message", "text": "hello world"}]}]}}).encode()
    rows = fi.parse_contacts("result.json", data)
    assert [(r["first_name"], r["phones"]) for r in rows] == [("Lena", ["+79990000006"])]


def test_html_table_without_script_noise():
    html = ("<html><script>var Hello='@notauser';</script><table>"
            "<tr><th>Имя</th><th>Телефон</th></tr>"
            "<tr><td>Ира</td><td>+79990000007</td></tr></table></html>").encode()
    rows = fi.parse_contacts("page.html", html)
    assert [(r["first_name"], r["phones"]) for r in rows] == [("Ира", ["+79990000007"])]
    refs, _ = _invite("page.html", html)
    assert refs == []


def test_zip_with_a_base_inside_and_site_code_skipped():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("base/clients.csv", "Имя;Телефон\nЮля;89990000008\n")
        z.writestr("site/app.js", "var phone='+79991112233'; function Alpha(){}")
        z.writestr("site/style.css", "body{color:#123456789012}")
    rows = fi.parse_contacts("архив.zip", buf.getvalue())
    assert [(r["first_name"], r["phones"]) for r in rows] == [("Юля", ["+79990000008"])]
    refs, phones = _invite("архив.zip", buf.getvalue())
    assert phones == ["+79990000008"] and refs == []


def test_utf16_and_cp1251_csv():
    text = "Имя;Телефон\nСвета;+79990000009\n"
    for data in (text.encode("utf-16"), text.encode("utf-16-le"), text.encode("cp1251")):
        rows = fi.parse_contacts("c.csv", data)
        assert [(r["first_name"], r["phones"]) for r in rows] == [
            ("Света", ["+79990000009"])], data[:10]


def test_old_xls_says_how_to_fix_in_russian():
    data = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 600
    with pytest.raises(dr.Unsupported) as e:
        fi.parse_contacts("old.xls", data)
    assert ".xlsx" in str(e.value) and "Excel" in str(e.value)
    with pytest.raises(ValueError) as e2:
        ilp.parse_invite_file("old.xls", data)
    assert ".xlsx" in str(e2.value)


def test_plain_phone_list_still_works():
    data = b"+79990000010\r\n89990000011\r\n\r\n"
    rows = fi.parse_contacts("phone 1.txt", data)
    assert [r["phones"] for r in rows] == [["+79990000010"], ["+79990000011"]]
    _, phones = _invite("phone 1.txt", data)
    assert phones == ["+79990000010", "+79990000011"]


def test_plain_username_list_in_txt_still_works():
    refs, _ = _invite("list.txt", b"@alpha\nbeta_user\n100200300\n@gamma @delta\n")
    assert refs == ["@alpha", "@beta_user", "100200300", "@gamma", "@delta"]
