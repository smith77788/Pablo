"""The channel modal keeps the public address out of an inline JS attribute."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CS = (ROOT / "mini_app/screens/channel_settings.js").read_text(encoding="utf-8")


def test_public_address_uses_a_separate_dom_handler():
    # Runtime behaviour (current card, invalid and private addresses, no writes)
    # lives in test_channel_settings_dom.py. Keep the DOM/text boundary explicit.
    markup = CS.split("data-cs-public>", 1)[0].rsplit("<button", 1)[-1]
    assert "type=\"button\"" in markup
    assert "onclick" not in markup
    assert "t.me/${esc(publicUsername)}" in CS
    assert "openTgUser(publicUsername)" in CS
