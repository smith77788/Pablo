"""Граница CRM: валидация карточки и безопасный перенос CSV."""
from __future__ import annotations

import csv
import io
from datetime import UTC, datetime

import pytest
from services import instagram as ig
from services import instagram_crm as crm


@pytest.mark.parametrize("value", [True, False, 0, -1, None, [], {}, "1.0", "١", "9" * 5000, 2**63])
def test_untrusted_ids_are_controlled_errors(value):
    with pytest.raises(ig.InstagramError):
        crm._id(value)


@pytest.mark.parametrize("value", [[], None, "", [1, True], [0], [1] * 101])
def test_empty_or_invalid_selection_never_means_every_contact(value):
    with pytest.raises(ig.InstagramError):
        crm._ids(value)


def test_followup_date_requires_timezone_and_is_normalized_to_utc():
    assert crm._date("2026-11-21T12:00:00+03:00") == datetime(2026, 11, 21, 9, tzinfo=UTC)
    assert crm._date(None) is None
    with pytest.raises(ig.InstagramError, match="часовой пояс"):
        crm._date("2026-11-21T12:00:00")


@pytest.mark.parametrize("value", ["0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-14:00"])
def test_followup_date_outside_utc_range_is_a_controlled_error(value):
    with pytest.raises(ig.InstagramError, match="диапазон"):
        crm._date(value)


@pytest.mark.parametrize("value", ["a\x00b", "a\ud800b"])
def test_invalid_database_text_is_rejected_at_boundary(value):
    with pytest.raises(ig.InstagramError, match="недопустимые"):
        crm._text(value, 200, "Имя")


def test_malformed_unicode_csv_is_a_controlled_error():
    with pytest.raises(ig.InstagramError, match="UTF-8"):
        crm._parse_csv("username,note\na,\ud800")


def test_csv_parser_accepts_own_export_metadata_without_losing_optout():
    text = "username,name,tags,note,stage,account,opted_out,followup_at,priority\r\ncustomer,Анна,заказ;тёплый,Позвонить,proposal,our.account,true,2026-11-21T12:00:00+03:00,high\r\n"
    rows, errors, duplicates, total = crm._parse_csv(text)
    assert not errors and duplicates == 0 and total == 1
    assert rows[0]["opted_out"] is True and rows[0]["priority"] == "high"
    assert rows[0]["followup_at"] == "2026-11-21T09:00:00+00:00"


def test_csv_reports_invalid_rows_and_duplicates_without_mutation():
    text = "username,stage\n@Anna,lead\nanna,won\ninvalid name,lead\nvalid,nonexistent\n"
    rows, errors, duplicates, total = crm._parse_csv(text)
    assert [r["username"] for r in rows] == ["anna"]
    assert duplicates == 1 and len(errors) == 2 and total == 4


@pytest.mark.parametrize("text", ["name\nАнна", "username,username\na,b", "username\n", "username\na,b"])
def test_invalid_csv_is_rejected_or_has_explicit_row_error(text):
    try:
        rows, errors, _, _ = crm._parse_csv(text)
    except ig.InstagramError:
        return
    assert errors and not rows


def test_csv_formula_cells_are_exported_as_text():
    raw = ["=IMPORTXML(1)", "  +cmd", "-5+6", "@SUM(1)", "\tformula", "Обычный текст"]
    output = io.StringIO(newline="")
    csv.writer(output).writerow([crm._csv_safe(v) for v in raw])
    values = next(csv.reader(io.StringIO(output.getvalue())))
    assert all(v.startswith("'") for v in values[:-1])
    assert values[-1] == raw[-1]


def test_preview_hash_is_bound_to_owner_account_and_exact_file():
    value = crm._preview_hash(42, 7, "username\na")
    assert value != crm._preview_hash(43, 7, "username\na")
    assert value != crm._preview_hash(42, 8, "username\na")
    assert value != crm._preview_hash(42, 7, "username\nb")
