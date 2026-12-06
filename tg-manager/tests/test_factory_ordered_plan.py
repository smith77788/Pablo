import pytest

from services.factory_ordered_plan import MAX_FACTORY_ORDERED_COUNT, build_factory_name_plan
from services.geo_username_fallback import MAX_ALTERNATIVES
from services.username_engine import is_valid_username


def test_one_resource_prefers_clean_reverse_then_short_alternatives():
    row, = build_factory_name_plan("Доставка Москва", "@dostavka_moskva", 1)
    assert row["title"] == "Доставка Москва"
    assert row["username"] == "dostavka_moskva"
    assert row["alternatives"][:3] == ["moskva_dostavka", "dostavka_moskva1", "moskva_dostavka1"]
    assert len(row["alternatives"]) <= MAX_ALTERNATIVES


def test_channel_and_chat_factory_addresses_are_reserved_before_fallbacks():
    rows = build_factory_name_plan("Доставка Москва", "dostavka_moskva", 2)
    assert [(row["title"], row["username"]) for row in rows] == [
        ("Доставка Москва", "dostavka_moskva"), ("Москва Доставка", "moskva_dostavka"),
    ]
    assert rows[0]["alternatives"][0] == "dostavka_moskva1"
    assert rows[1]["alternatives"][0] == "moskva_dostavka1"
    addresses = [x for row in rows for x in [row["username"], *row["alternatives"]]]
    assert len(addresses) == len(set(addresses))


@pytest.mark.parametrize("suffix", ["bot", "_bot"])
def test_bots_keep_selected_suffix_in_primary_and_alternatives(suffix):
    row, = build_factory_name_plan("Помощник города", "help_town_bot", 1, bot_suffix=suffix)
    assert row["username"] == "help_town" + suffix
    assert row["alternatives"][:3] == [
        "town_help" + suffix, "help_town1" + suffix, "town_help1" + suffix,
    ]
    for addr in [row["username"], *row["alternatives"]]:
        assert addr.endswith("_bot") == (suffix == "_bot")
        assert is_valid_username(addr)


def test_sparse_plan_of_500_rejects_long_numbering():
    with pytest.raises(ValueError, match="только 37 уникальных"):
        build_factory_name_plan("План", "publicdesk", 500)


@pytest.mark.parametrize("suffix", [None, "bot", "_bot"])
def test_primary_and_retry_addresses_keep_at_most_one_extra_symbol(suffix):
    from itertools import permutations

    args = "News", "news_harbor_weather", 240
    rows = build_factory_name_plan(*args, bot_suffix=suffix)
    assert rows == build_factory_name_plan(*args, bot_suffix=suffix)
    clean = {"_".join(p) for p in permutations(("news", "harbor", "weather"))}
    tail = suffix or ""
    assert {r["username"] for r in rows[:6]} == {word + tail for word in clean}
    addresses = [x for r in rows for x in (r["username"], *r["alternatives"])]
    assert len(addresses) == len(set(addresses))
    for address in addresses:
        assert is_valid_username(address)
        assert address.endswith(tail)
        base = address.removesuffix(tail) if tail else address
        assert base in clean or any(base[:i] + base[i + 1:] in clean
                                    for i, c in enumerate(base) if c.isalnum())


def test_many_keywords_are_bounded_without_materializing_factorial_permutations():
    # 15 unique keys already represent >1 trillion possible orders.
    keys = "a b c d e f g h i j k l m n o"
    rows = build_factory_name_plan(keys, keys, MAX_FACTORY_ORDERED_COUNT)
    assert len(rows) == MAX_FACTORY_ORDERED_COUNT
    assert len({row["username"] for row in rows}) == MAX_FACTORY_ORDERED_COUNT
    assert rows[0]["username"] == keys.replace(" ", "_")


def test_missing_username_does_not_make_a_channel_or_chat_public():
    assert build_factory_name_plan("Личный проект", "", 1) == [
        {"title": "Личный проект", "username": None, "alternatives": []}
    ]
    with pytest.raises(ValueError, match="Для бота"):
        build_factory_name_plan("Личный проект", "", 1, bot_suffix="bot")


@pytest.mark.parametrize("count", [0, 501, True])
def test_invalid_count_is_rejected_before_planning(count):
    with pytest.raises(ValueError, match="1 до 500"):
        build_factory_name_plan("Проект", "project", count)


def test_trailing_bot_token_does_not_insert_an_extra_separator_before_short_variant():
    row, = build_factory_name_plan("Служба", "help town bot", 1, bot_suffix="bot")
    assert row["username"] == "help_townbot"
    assert row["alternatives"][:2] == ["town_helpbot", "help_town1bot"]


def test_factory_ordered_plan_expands_existing_spintax_fields():
    one = build_factory_name_plan("{{Помощник|Гид}} Москва", "{{guide|help}}_moskva", 4, bot_suffix="bot")
    again = build_factory_name_plan("{{Помощник|Гид}} Москва", "{{guide|help}}_moskva", 4, bot_suffix="bot")
    assert one == again
    assert all("{" not in r["title"] and r["username"].endswith("bot") for r in one)
    assert any("guide" in r["username"] for r in one)
    assert any("help" in r["username"] for r in one)
