"""Шаблон — текст, а не выражение; чужие профили и формулы не исполняются."""
from __future__ import annotations

import pytest
from services.instagram import InstagramError
from services.instagram_templates import parse_template, render_template
from services.mini_app_instagram_campaigns import report_csv


@pytest.mark.parametrize("text", ["{name.__class__}", "{username[0]}", "{name!r}",
                                  "{name:20}", "{}", "{secret}", "{name", "", "a" * 1001])
def test_only_two_plain_substitutions_are_allowed(text):
    with pytest.raises(InstagramError):
        parse_template(text)


def test_render_is_literal_and_does_not_expand_contact_data():
    assert render_template("Привет, {name}! @{username}. {{Скобки}}", {
        "peer_name": "{username.__class__}<script>", "peer_username": "customer"}) == (
        "Привет, {username.__class__}<script>! @customer. {Скобки}")


def test_fallback_name_and_expansion_length():
    assert render_template("Привет, {name}", {"peer_username": "customer"}) == "Привет, customer"
    with pytest.raises(InstagramError, match="После подстановки"):
        render_template("{name}" * 150, {"peer_name": "a" * 100})


def test_csv_is_human_readable_and_disarms_formulas():
    result = report_csv({"targets": [{"thread_id": 1, "status": "uncertain", "message": "=HYPERLINK(\"http://x\")", "created_at": None}]})
    assert "Доставка не подтверждена" in result
    assert "'=HYPERLINK" in result
