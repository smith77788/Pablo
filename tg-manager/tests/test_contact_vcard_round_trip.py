"""An exported vCard keeps punctuation, line breaks and UTF-8 intact."""
from services.contacts_hub.export_engine import _vcf_text
from services.contacts_hub.file_import import _parse_vcard


def test_exported_multilingual_card_round_trips():
    row = {
        "first_name": "Олена; Анна", "last_name": "Коваль, Смит\\",
        "patronymic": "Іванівна", "display_name": "Олена, Коваль",
        "company": "Відділ; Київ", "position": "Редактор",
        "notes": "Перша частина\r\nДруга, BEGIN:VCARD у тексті; шлях \\ ок. " + "Україна🙂" * 57,
        "phones": '["+380671234567", null, 23]', "emails": '{"a": "не список"}',
        "websites": '["https://example.test/a;b?q=a,b", "невірний\\nрядок"]',
    }
    raw = _vcf_text([row]).encode()
    assert raw.endswith(b"END:VCARD\r\n")
    assert b"\r\n " in raw
    raw_lines = raw.split(b"\r\n")
    assert all(len(line) <= 75 for line in raw_lines)
    for line in raw_lines:
        line.decode("utf-8")
    parsed, = _parse_vcard(raw)
    for field in ("first_name", "last_name", "patronymic", "display_name", "company"):
        assert parsed[field] == row[field]
    assert parsed["notes"] == row["notes"].replace("\r\n", "\n")
    assert parsed["phones"] == ["+380671234567"]
    assert b"URL:https://example.test/a;b?q=a,b\r\n" in raw
    assert b"EMAIL:" not in raw
    assert b"\n" not in raw.replace(b"\r\n", b"")


def test_plain_legacy_vcards_remain_readable():
    raw = b"BEGIN:VCARD\nVERSION:3.0\nN:Doe;Jane;;;\nFN:Jane Doe\nTEL:+380671234567\nEND:VCARD\n"
    parsed, = _parse_vcard(raw)
    assert (parsed["first_name"], parsed["last_name"], parsed["display_name"]) == ("Jane", "Doe", "Jane Doe")
