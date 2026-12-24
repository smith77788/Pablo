"""Owner-nominated source metadata only. No web or Telegram lookups."""
import pytest

from services import community_source_catalog as catalog


def test_paste_preview_normalizes_links_and_deduplicates():
    result = catalog.preview(
        "https://t.me/Example_Channel — Обзор\n"
        "https://EXAMPLE.COM — Медиа\n"
        "https://t.me/example_channel/ — повтор\n"
        "https://example.com/ — повтор\n"
        "https://example.org/ — Форум"
    )
    assert result["duplicates"] == 2
    assert result["items"] == [
        {"url": "https://t.me/example_channel", "title": "Обзор", "kind": "telegram_handle"},
        {"url": "https://example.com/", "title": "Медиа", "kind": "website"},
        {"url": "https://example.org/", "title": "Форум", "kind": "website"},
    ]


@pytest.mark.parametrize("value", [
    "https://t.me/+private", "https://t.me/joinchat/abc", "https://t.me/addlist/abc",
    "https://t.me/Example_Channel/123", "https://t.me/share", "http://example.com",
    "https://user:pass@example.com", "https://example.com/?secret=one",
    "https://example.com/#private", "https://127.0.0.1/", "https://localhost/",
    "https://host.internal/", "https://example.com:443/", "https://example.com/private/path",
    "https://example.com/ — <img>", "https://example.com/ — \x00bad",
])
def test_invalid_reference_fails_closed_without_echo(value):
    with pytest.raises(ValueError, match="Строка 1") as exc:
        catalog.preview(value)
    assert value not in str(exc.value)


def test_no_partial_preview_on_invalid_second_line():
    with pytest.raises(ValueError, match="Строка 2"):
        catalog.preview("https://example.com/ — Допустим\nhttps://t.me/+private")


def test_bounded_input():
    with pytest.raises(ValueError):
        catalog.preview("")
    with pytest.raises(ValueError):
        catalog.preview("\n".join(f"https://example{i}.com/" for i in range(41)))
