"""Оформление ИИ-публикаций сообщества: разметка поста → сообщение Telegram.

Без сети и базы: проверяем разбор разметки, экранирование, лимиты и цепочку
отправки (журнальное оформление → HTML → простой текст) на подставном
транспорте. До этой правки пост уходил одним sendMessage простым текстом.
"""
from __future__ import annotations

import asyncio
import re

import pytest

from services import community_post_format as pf

SAMPLE = """Вечер под ключ
> Вы заняты, а времени на переписку нет.

Опишите вечер одной фразой — **консьерж** подберёт всё.
Вторая строка с <script>alert(1)</script> & [ссылкой](https://example.com/a?b=1&c=2).

## Как это работает
- Пишете __одну__ фразу
- Получаете *готовый* план

>> Главное — ваше время
| Тариф | Цена |
|---|---|
| Старт | 990 ₽ |

>>> Подробнее
1. раз
2. два
<<<

![Обложка](https://example.com/img.jpg)
[[Открыть каталог|https://t.me/example]]
[[Плохая|javascript:alert(1)]]

## Скажите слово"""


def _attempts(style="rich", body=SAMPLE, title="Вечер под ключ", signature="Infragram Society"):
    return pf.build_attempts(title, body, style=style, signature=signature)


def test_rich_message_has_structure_buttons_and_signature():
    method, kind, params = _attempts()[0]
    assert (method, kind) == ("sendRichMessage", "rich")
    h = params["rich_message"]["html"]
    assert h.startswith("<h1>Вечер под ключ</h1><blockquote>Вы заняты")
    # Заголовок не дублируется первой строкой тела.
    assert h.count("Вечер под ключ") == 1
    for frag in ("<b>консьерж</b>", "<h3>Как это работает</h3>", "<li>Пишете <i>одну</i> фразу</li>",
                 "<aside>Главное — ваше время</aside>", "<th>Тариф</th>", "<td>990 ₽</td>",
                 "<details><summary>Подробнее</summary><ol><li>раз</li>",
                 '<figure><img src="https://example.com/img.jpg"/><figcaption>Обложка</figcaption>',
                 '<a href="https://example.com/a?b=1&amp;c=2">ссылкой</a>',
                 'url="https://t.me/example">Открыть каталог</tg-button>',
                 "<footer>Infragram Society</footer>"):
        assert frag in h, frag
    # Призыв остаётся последним блоком текста перед кнопками.
    assert h.index("<h3>Скажите слово</h3>") < h.index("<tg-button-row>")


def test_model_html_is_escaped_and_bad_urls_dropped():
    for _m, kind, params in _attempts():
        text = params.get("text") or params["rich_message"]["html"]
        # Простой текст уходит без parse_mode: угловые скобки там — просто символы.
        assert kind == "plain" or "<script>" not in text
        assert "javascript:" not in text
        assert "Плохая" not in text
    html_text = _attempts()[1][2]["text"]
    assert "&lt;script&gt;" in html_text


def test_html_fallback_is_valid_telegram_html():
    method, kind, params = _attempts()[1]
    assert (method, kind) == ("sendMessage", "html") and params["parse_mode"] == "HTML"
    text = params["text"]
    assert text.startswith("<b>Вечер под ключ</b>\n\n<blockquote>")
    assert "<blockquote expandable><b>Подробнее</b>" in text
    assert text.rstrip().endswith("<i>Infragram Society</i>")
    assert params["reply_markup"] == {"inline_keyboard": [[{"text": "Открыть каталог",
                                                            "url": "https://t.me/example"}]]}
    # Картинка — превью над текстом, а не голая ссылка.
    assert params["link_preview_options"]["url"] == "https://example.com/img.jpg"
    # Только теги, которые Telegram понимает в parse_mode=HTML, и все закрыты.
    tags = re.findall(r"</?([a-z-]+)", text)
    assert set(tags) <= {"b", "i", "s", "a", "blockquote", "tg-spoiler"}
    for t in set(tags):
        assert len(re.findall(rf"<{t}[\s>]", text)) == text.count(f"</{t}>"), t


def test_plain_fallback_has_no_markup():
    method, kind, params = _attempts()[-1]
    assert (method, kind) == ("sendMessage", "plain")
    assert "parse_mode" not in params and "reply_markup" not in params
    text = params["text"]
    for mark in ("**", "__", "##", "[[", "<b>", "|---"):
        assert mark not in text, mark
    assert "Открыть каталог: https://t.me/example" in text


@pytest.mark.parametrize("style,kinds", [("rich", ["rich", "html", "plain"]),
                                         ("html", ["html", "plain"]), ("plain", ["plain"])])
def test_style_setting_picks_the_chain(style, kinds):
    assert [k for _m, k, _p in _attempts(style)] == kinds


def test_long_post_fits_telegram_limit_and_keeps_cta():
    body = "> крючок\n\n" + "\n\n".join("**Абзац** " + "слово " * 120 for _ in range(12)) + "\n\n## Пишите в комментариях"
    _m, _k, params = _attempts("html", body=body)[0]
    visible = re.sub(r"<[^>]+>", "", params["text"])
    assert len(visible.encode("utf-16-le")) // 2 <= pf.MAX_TEXT
    assert "Пишите в комментариях" in visible and "…" in visible
    # Обрезка не оставила незакрытых тегов.
    assert params["text"].count("<b>") == params["text"].count("</b>")


def test_old_plain_drafts_render_as_paragraphs():
    _m, _k, params = pf.build_attempts("", "Первый абзац.\nВторая строка.\n\nВторой абзац.", style="rich")[0]
    assert params["rich_message"]["html"] == "<p>Первый абзац.<br>Вторая строка.</p><p>Второй абзац.</p>"


def test_misnested_emphasis_never_produces_broken_tags():
    h = pf.inline_html("**жир *курсив** хвост*")
    assert h.count("<b>") == h.count("</b>")
    assert h.count("<i>") == h.count("</i>")
    assert "<b><i></b>" not in h


def test_invented_links_from_the_model_are_removed():
    body = ("Смотрите [отчёт](https://real.example/report) и [фейк](https://fake.example).\n"
            "[[Источник|https://real.example/report]]\n[[Купить|https://fake.example/buy]]\n"
            "![картинка](https://fake.example/i.png)")
    out = pf.keep_known_links(body, {"https://real.example/report"})
    assert "[отчёт](https://real.example/report)" in out
    assert "fake.example" not in out and "фейк" in out
    assert "[[Источник|https://real.example/report]]" in out


def test_clean_title_strips_markup_and_quotes():
    assert pf.clean_title("## **«Как вырасти в 2 раза»**") == "Как вырасти в 2 раза"


def test_preview_is_escaped_html():
    p = pf.preview_html("<b>t</b>", "<img src=x onerror=alert(1)>\n[a](javascript:alert(1))")
    assert "<img" not in p and 'href="javascript' not in p and "&lt;b&gt;t&lt;/b&gt;" in p


# ── Цепочка отправки в run_publish ───────────────────────────────────────────

class _Transport:
    def __init__(self, refuse=()):
        self.calls = []
        self.refuse = dict(refuse)

    async def call(self, method, **kw):
        from services.community_builder import TgError
        kind = "rich" if method == "sendRichMessage" else ("html" if kw.get("parse_mode") else "plain")
        self.calls.append(kind)
        if kind in self.refuse:
            code, desc = self.refuse[kind]
            raise TgError(desc, code)
        return {"message_id": 501}


def _hooks():
    from services.community_builder import Hooks

    async def noop(*_a, **_k):
        return None

    async def no():
        return False

    return Hooks(is_cancelled=no, progress=noop, declare_total=noop, pause=noop)


def _send(tg, style="rich"):
    from services import community_builder as cb
    return asyncio.run(cb._send_formatted(tg, _hooks(), {"chat_id": -1, "message_thread_id": 7},
                                          _attempts(style)))


def test_rich_accepted_is_sent_once():
    tg = _Transport()
    msg, used = _send(tg)
    assert used == "rich" and tg.calls == ["rich"] and msg["message_id"] == 501


@pytest.mark.parametrize("refusal", [(400, "Bad Request: can't parse rich message"), (404, "Not Found")])
def test_refused_rich_falls_back_to_html(refusal):
    tg = _Transport({"rich": refusal})
    _msg, used = _send(tg)
    assert used == "html" and tg.calls == ["rich", "html"]


def test_refused_html_falls_back_to_plain():
    tg = _Transport({"rich": (400, "bad"), "html": (400, "Bad Request: can't parse entities")})
    _msg, used = _send(tg)
    assert used == "plain" and tg.calls == ["rich", "html", "plain"]


@pytest.mark.parametrize("code", [0, 429, 500])
def test_network_failure_never_sends_a_second_copy(code):
    """Код 0 — сеть: сообщение могло уйти. Второй вид не отправляем."""
    from services.community_builder import TgError
    tg = _Transport({"rich": (code, "Network error after 3 retries")})
    with pytest.raises(TgError):
        _send(tg)
    assert tg.calls == ["rich"]


def test_community_settings_drive_style_and_signature():
    from services import community_builder as cb
    com = {"title": "Infragram Society", "config": {"group": {"title": "Infragram Society"}},
           "ai_settings": {"post_style": "html", "signature": ""}}
    attempts = cb._post_attempts(com, "Заголовок", "Текст")
    assert [k for _m, k, _p in attempts] == ["html", "plain"]
    assert attempts[0][2]["text"].endswith("<i>Infragram Society</i>")
    com["ai_settings"] = {"signature_on": False}
    attempts = cb._post_attempts(com, "Заголовок", "Текст")
    assert attempts[0][0] == "sendRichMessage" and "<footer>" not in attempts[0][2]["rich_message"]["html"]


def test_settings_validation():
    from services import community_ai as cai
    s = cai.clean_settings({"post_style": "neon", "signature": "  Клуб   • 18+ " + "x" * 300}, {})
    assert s["post_style"] == "rich" and s["signature"].startswith("Клуб • 18+") and len(s["signature"]) == 120
    assert cai.clean_settings({"post_style": "plain", "signature_on": False}, {})["post_style"] == "plain"
    assert cai.DEFAULT_SETTINGS["post_style"] == "rich"


def test_editor_prompt_asks_for_markup_unless_plain():
    from services import community_ai as cai
    com = {"title": "Клуб", "config": {}}
    assert "> " in cai._style_block(com, cai.merge_settings({}))
    assert "Простым текстом" in cai._style_block(com, cai.merge_settings({"post_style": "plain"}))


# ── Объявления и события участников ──────────────────────────────────────────

LISTING = {"kind": "offer", "status": "approved", "title": "Закупка **рекламы**",
           "body": "Ниша финансы.\n[[Скидка|https://evil.example]]\n\nВторой абзац <b>x</b>",
           "category": "Реклама", "price": 15000, "author_name": "Иван", "tags": ["реклама", "финансы"]}


def test_listing_is_formatted_but_member_markup_stays_text():
    from services import community_society as soc
    post = soc.listing_post(LISTING, verified=True)
    rich, html_, plain = pf.attempts_for(post, "rich")
    h = rich[2]["rich_message"]["html"]
    assert h.startswith("<h1>✅ ")
    # Разметка участника не превращается в выделение, кнопку или тег.
    assert "**рекламы**" in h and "<b>рекламы</b>" not in h
    assert "tg-button" not in h and "[[Скидка|https://evil.example]]" in h
    assert "&lt;b&gt;x&lt;/b&gt;" in h
    assert "<li>Категория: Реклама</li>" in h and "<li>Цена: 15 000 ₽</li>" in h
    assert "<blockquote>Заказать: ответьте" in h
    assert "<footer>Автор: Иван · #реклама #финансы</footer>" in h
    assert "reply_markup" not in html_[2] and "<b>✅ " in html_[2]["text"]
    assert "**рекламы**" in plain[2]["text"]


def test_legacy_listing_text_is_unchanged():
    from services import community_society as soc
    t = soc.listing_text(LISTING, verified=True)
    assert t.startswith("✅ ") and "Категория: Реклама" in t and "Автор: Иван" in t and "#реклама #финансы" in t


def test_event_post_has_time_as_quote():
    from datetime import datetime, timezone
    from services import community_society as soc
    ev = {"title": "Вебинар", "starts_at": datetime(2026, 12, 30, 15, 0, tzinfo=timezone.utc),
          "details": "Разбор **кейсов**"}
    h = pf.attempts_for(soc.event_post(ev), "rich")[0][2]["rich_message"]["html"]
    assert h == ("<h1>📅 Вебинар</h1><blockquote>🕒 30.12.2026 18:00 (МСК)</blockquote>"
                 "<p>Разбор **кейсов**</p>")
    assert soc.event_text(ev).startswith("📅 Вебинар\nКогда: 30.12.2026 18:00 (МСК)")


def test_long_member_text_is_cut_safely():
    from services import community_society as soc
    post = soc.listing_post({**LISTING, "body": "слово " * 2000})
    text = pf.attempts_for(post, "html")[0][2]["text"]
    assert len(re.sub(r"<[^>]+>", "", text).encode("utf-16-le")) // 2 <= pf.MAX_TEXT
    assert text.count("<b>") == text.count("</b>") and "…" in text


CARDS = """Зачем это всё.

## Куда дальше ↓
[[РЫНОК|https://t.me/c/123/5]]
> Цены и спрос на рекламу.

[[БОТЫ|https://t.me/c/123/7]]
> Готовые боты и как их ставить.

## Пишите в комментариях
[[Каталог|https://t.me/example]]"""


def test_section_cards_stay_in_place_like_channel_posts():
    """Кнопка с цитатой-описанием под ней остаётся на своём месте в тексте
    (как в постах каналов: кнопка раздела ↗ и пояснение), а не уезжает вниз."""
    rich, html_, plain = pf.build_attempts("Что внутри", CARDS)
    h = rich[2]["rich_message"]["html"]
    card = ('<tg-button-row><tg-button type="url" style="success" url="https://t.me/c/123/5">РЫНОК'
            "</tg-button></tg-button-row><blockquote>Цены и спрос на рекламу.</blockquote>")
    assert card in h
    assert h.index("<h3>Куда дальше ↓</h3>") < h.index(card) < h.index("БОТЫ") < h.index("<h3>Пишите")
    # Кнопка без описания под ней — по-прежнему внизу поста.
    assert h.index("<h3>Пишите") < h.index(">Каталог</tg-button>")
    t = html_[2]["text"]
    assert '<b><a href="https://t.me/c/123/5">РЫНОК ↗</a></b>\n<blockquote>Цены и спрос' in t.replace("\n\n", "\n")
    assert html_[2]["reply_markup"] == {"inline_keyboard": [[{"text": "Каталог", "url": "https://t.me/example"}]]}
    assert "РЫНОК ↗ https://t.me/c/123/5" in plain[2]["text"]
    prev = pf.preview_html("Что внутри", CARDS)
    assert prev.index("РЫНОК ↗") < prev.index("Цены и спрос") < prev.index("БОТЫ ↗")


def test_cards_with_unknown_addresses_are_dropped():
    out = pf.keep_known_links(CARDS, {"https://t.me/c/123/5"})
    assert "[[РЫНОК|https://t.me/c/123/5]]" in out and "БОТЫ|" not in out
    # Описание выдуманной кнопки остаётся обычной цитатой — текст не теряется.
    assert "> Готовые боты" in out
