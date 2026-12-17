"""Правила клонирования (R9): замены, свои ссылки, пропуск, тема, перевод.

Проверяем на настоящих классах разметки Telethon: смещения в UTF-16, поэтому
в текстах есть эмодзи (две единицы UTF-16) — на них ломается наивный подсчёт.
"""
import asyncio

import pytest

from services import clone_rules as cr


class _Entity:
    """Как сущность разметки Telethon: offset и length в единицах UTF-16.

    В тестах telethon заменён заглушкой (conftest), поэтому классы с теми же
    именами объявлены здесь; модуль различает разметку по имени класса.
    """

    def __init__(self, offset, length, url=None):
        self.offset, self.length = offset, length
        if url is not None:
            self.url = url

    def __eq__(self, other):
        return type(self) is type(other) and vars(self) == vars(other)


class MessageEntityBold(_Entity):
    """Жирный."""


class MessageEntityItalic(_Entity):
    """Курсив."""


class MessageEntityTextUrl(_Entity):
    """Ссылка, скрытая за словом."""


class MessageEntityUrl(_Entity):
    """Видимый адрес."""


def run(coro):
    return asyncio.run(coro)


def piece(text, entity):
    """Текст под сущностью — считая смещения в UTF-16, как Telegram."""
    raw = text.encode("utf-16-le")
    return raw[entity.offset * 2:(entity.offset + entity.length) * 2].decode("utf-16-le")


# ── проверка правил ──────────────────────────────────────────────────────────

def test_empty_rules_mean_copy_as_is():
    assert cr.normalize_rules(None) == {}
    assert cr.normalize_rules({}) == {}
    assert cr.normalize_rules({"replace": [], "link": "", "topic_id": 0}) == {}


def test_rules_are_normalized():
    rules = cr.normalize_rules({
        "replace": [["Старый бренд", "Новый бренд"]],
        "link": "  https://example.org/shop ",
        "topic_id": "17",
        "translate_to": "en",
    })
    assert rules == {
        "replace": [["Старый бренд", "Новый бренд"]],
        "link": "https://example.org/shop",
        "topic_id": 17,
        "translate_to": "en",
    }


@pytest.mark.parametrize("raw, words", [
    ("строка", "не словарём"),
    ({"replace": "a=b"}, "не списком"),
    ({"replace": [["a"]]}, "пара строк"),
    ({"replace": [["", "x"]]}, "пустое"),
    ({"replace": [["a" * 501, "b"]]}, "длиннее"),
    ({"replace": [["a", "b"]] * 51}, "больше 50"),
    ({"link": "example.org"}, "https://"),
    ({"link": "https://a b"}, "https://"),
    ({"link": "https://x.org", "skip_links": True}, "Либо"),
    ({"topic_id": "abc"}, "целое"),
    ({"topic_id": -3}, "положительное"),
    ({"translate_to": "English"}, "код"),
])
def test_bad_rules_are_refused_with_a_reason(raw, words):
    with pytest.raises(cr.CloneRulesError) as err:
        cr.normalize_rules(raw)
    assert words in str(err.value)


# ── замены и разметка ────────────────────────────────────────────────────────

def test_surrogate_helpers_match_utf16():
    text = "a🚀б👍🏽"
    s = cr.add_surrogate(text)
    assert len(s) == len(text.encode("utf-16-le")) // 2
    assert cr.del_surrogate(s) == text


def test_rewriting_does_not_change_the_original_entities():
    ents = [MessageEntityTextUrl(offset=0, length=4, url="https://old.example")]
    rules = cr.normalize_rules({"link": "https://my.example", "replace": [["тут", "здесь"]]})
    run(cr.apply_rules("тут ссылка", ents, rules))
    assert ents == [MessageEntityTextUrl(offset=0, length=4, url="https://old.example")]


def test_without_rules_text_and_entities_are_unchanged():
    ents = [MessageEntityBold(offset=0, length=3)]
    text, out = run(cr.apply_rules("Hey there", ents, {}))
    assert text == "Hey there" and out == ents


def test_replacement_moves_entities_after_it_by_utf16_units():
    text = "🔥 Акция в Старый бренд! Подробнее"
    # «Подробнее» жирным: смещение в UTF-16 — эмодзи занимает две единицы
    start = len("🔥 Акция в Старый бренд! ".encode("utf-16-le")) // 2
    ents = [MessageEntityBold(offset=start, length=len("Подробнее"))]
    rules = cr.normalize_rules({"replace": [["Старый бренд", "Бренд"]]})
    new_text, out = run(cr.apply_rules(text, ents, rules))
    assert new_text == "🔥 Акция в Бренд! Подробнее"
    assert piece(new_text, out[0]) == "Подробнее"


def test_replacement_inside_formatting_resizes_it():
    text = "Купить у Старый бренд сегодня"
    ents = [MessageEntityItalic(offset=len("Купить у "), length=len("Старый бренд сегодня"))]
    rules = cr.normalize_rules({"replace": [["Старый бренд", "Нас"]]})
    new_text, out = run(cr.apply_rules(text, ents, rules))
    assert new_text == "Купить у Нас сегодня"
    assert piece(new_text, out[0]) == "Нас сегодня"


def test_formatting_that_only_covered_removed_text_is_dropped():
    text = "Цена: скидка 10% только сегодня"
    ents = [MessageEntityBold(offset=len("Цена: "), length=len("скидка 10%"))]
    rules = cr.normalize_rules({"replace": [["скидка 10% ", ""]]})
    new_text, out = run(cr.apply_rules(text, ents, rules))
    assert new_text == "Цена: только сегодня"
    assert out == []


def test_longer_replacement_wins_and_replaced_text_is_not_replaced_again():
    rules = cr.normalize_rules({"replace": [["кот", "пёс"], ["котик", "щенок"], ["пёс", "кот"]]})
    text, _ = run(cr.apply_rules("котик и кот", [], rules))
    assert text == "щенок и пёс"


def test_emoji_inside_replacement_counts_in_utf16():
    text = "Старт 🚀 Финиш"
    ents = [MessageEntityBold(offset=len("Старт 🚀 ".encode("utf-16-le")) // 2, length=5)]
    rules = cr.normalize_rules({"replace": [["Старт 🚀", "🎉🎉 Начало"]]})
    new_text, out = run(cr.apply_rules(text, ents, rules))
    assert new_text == "🎉🎉 Начало Финиш"
    assert piece(new_text, out[0]) == "Финиш"


# ── ссылки ───────────────────────────────────────────────────────────────────

def test_link_rule_replaces_visible_and_hidden_links():
    text = "Заходи: https://old.example/promo?x=1. И в t.me/oldbot, а также сюда."
    hidden_at = text.index("сюда")
    ents = [MessageEntityTextUrl(offset=hidden_at, length=4, url="https://old.example/hidden")]
    rules = cr.normalize_rules({"link": "https://my.example/go"})
    new_text, out = run(cr.apply_rules(text, ents, rules))
    assert new_text == "Заходи: https://my.example/go. И в https://my.example/go, а также сюда."
    assert out[0].url == "https://my.example/go"
    assert piece(new_text, out[0]) == "сюда"


def test_link_rule_leaves_plain_domains_and_words_alone():
    rules = cr.normalize_rules({"link": "https://my.example"})
    text, _ = run(cr.apply_rules("Сайт example.com и слово.Слово", [], rules))
    assert text == "Сайт example.com и слово.Слово"


def test_posts_with_links_are_skipped_when_asked():
    rules = cr.normalize_rules({"skip_links": True})
    assert run(cr.apply_rules("Смотри www.example.org", [], rules)) is None
    hidden = [MessageEntityTextUrl(offset=0, length=4, url="https://x.org")]
    assert run(cr.apply_rules("Тут ссылка", hidden, rules)) is None
    auto = [MessageEntityUrl(offset=0, length=4)]
    assert run(cr.apply_rules("x.io", auto, rules)) is None
    text, _ = run(cr.apply_rules("Без ссылок, просто текст.", [], rules))
    assert text == "Без ссылок, просто текст."


# ── перевод ──────────────────────────────────────────────────────────────────

def test_translation_comes_first_then_links_and_replacements():
    calls = []

    async def translate(text, lang):
        calls.append((text, lang))
        return "Buy at OldBrand: https://old.example"

    rules = cr.normalize_rules({
        "translate_to": "en",
        "replace": [["OldBrand", "NewBrand"]],
        "link": "https://my.example",
    })
    ents = [MessageEntityBold(offset=0, length=6)]
    text, out = run(cr.apply_rules("Купи у OldBrand: https://old.example", ents, rules,
                                   translate=translate))
    assert calls == [("Купи у OldBrand: https://old.example", "en")]
    assert text == "Buy at NewBrand: https://my.example"
    assert out == []  # смещения переведённого текста другие — разметку не переносим


def test_translation_without_translator_or_answer_stops_the_post():
    rules = cr.normalize_rules({"translate_to": "de"})
    with pytest.raises(cr.CloneRulesError, match="не подключён"):
        run(cr.apply_rules("Привет", [], rules))

    async def empty(text, lang):
        return "  "

    with pytest.raises(cr.CloneRulesError, match="не получен"):
        run(cr.apply_rules("Привет", [], rules, translate=empty))


def test_empty_caption_is_not_sent_to_translator():
    async def boom(text, lang):
        raise AssertionError("переводчик не должен вызываться")

    rules = cr.normalize_rules({"translate_to": "en"})
    assert run(cr.apply_rules("", [], rules, translate=boom)) == ("", [])
