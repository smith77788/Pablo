"""Свои эмодзи Infragram в ИИ-постах: набор, замена и запасной вариант."""
from __future__ import annotations

import asyncio

from PIL import Image

from services import community_emoji as ce
from services import community_post_format as pf

EMAP = {"📊": "111", "⚙": "222", "🚀": "333"}


def test_pack_files_are_telegram_custom_emoji():
    items = ce.pack()
    assert len(items) >= 20 and len({i["emoji"] for i in items}) == len(items)
    for it in items:
        im = Image.open(ce.PACK_DIR / f"{it['key']}.webp")
        assert im.format == "WEBP" and im.size == (100, 100) and im.mode == "RGBA", it["key"]


def test_plain_emoji_become_custom_outside_tags_and_buttons():
    html = ('<h1>📊 Рынок</h1><p>Настройки ⚙️ и <a href="https://x.example/📊">ссылка</a></p>'
            '<tg-button-row><tg-button type="url" url="https://t.me/x">🚀 Запуск</tg-button></tg-button-row>')
    out = ce.decorate_html(html, EMAP)
    assert out.startswith('<h1><tg-emoji emoji-id="111">📊</tg-emoji> Рынок</h1>')
    assert '<tg-emoji emoji-id="222">⚙️</tg-emoji>' in out
    assert 'href="https://x.example/📊"' in out and ">🚀 Запуск</tg-button>" in out
    assert ce.decorate_html(html, {}) == html


def test_custom_variant_goes_first_and_plain_stays_as_fallback():
    attempts = pf.build_attempts("📊 Рынок в январе", "🚀 Вступление.\n\nТекст")
    out = ce.with_custom_emoji(attempts, EMAP)
    assert [k for _m, k, _p in out] == ["rich+emoji", "rich", "html+emoji", "html", "plain"]
    assert "<tg-emoji" in out[0][2]["rich_message"]["html"] and "<tg-emoji" not in out[1][2]["rich_message"]["html"]
    assert "<tg-emoji" in out[2][2]["text"] and "<tg-emoji" not in out[4][2]["text"]
    assert ce.with_custom_emoji(attempts, {}) == attempts


def test_set_is_created_once_then_read(monkeypatch):
    from services import bot_api
    calls, created = [], []
    ce._STATE.update(map=None, failed_at=0.0)

    async def fake_call(_s, _t, method, **p):
        calls.append(method)
        if method == "getMe":
            return {"ok": True, "result": {"username": "MEXAHI3MBOT"}}
        if method == "getStickerSet":
            if not created:
                return {"ok": False, "error_code": 400, "description": "Bad Request: STICKERSET_INVALID"}
            return {"ok": True, "result": {"title": ce.TITLE,
                                           "stickers": [{"emoji": "📊", "custom_emoji_id": "9"},
                                                        {"emoji": "⚙️", "custom_emoji_id": "8"}]}}
        raise AssertionError(method)

    async def fake_create(_session, _token, owner_id, name):
        created.append((owner_id, name))

    monkeypatch.setattr(bot_api, "_call", fake_call)
    monkeypatch.setattr(ce, "_create", fake_create)
    monkeypatch.setattr("config.ADMIN_IDS", [42], raising=False)
    tg = type("Tg", (), {"_session": object(), "_token": "t"})()
    try:
        assert asyncio.run(ce.emoji_map(tg)) == {"📊": "9", "⚙": "8"}
        assert created == [(42, "infragram_by_mexahi3mbot")]
        asyncio.run(ce.emoji_map(tg))
        assert calls.count("getMe") == 1      # второй раз — из памяти процесса
    finally:
        ce._STATE.update(map=None, failed_at=0.0)


def test_no_set_means_posts_go_out_as_before(monkeypatch):
    from services import bot_api
    ce._STATE.update(map=None, failed_at=0.0)

    async def broken(*_a, **_k):
        return {"ok": False, "error_code": 400, "description": "Bad Request: USER_ID_INVALID"}

    async def fail_create(*_a):
        raise RuntimeError("Bad Request: USER_ID_INVALID")

    monkeypatch.setattr(bot_api, "_call", broken)
    monkeypatch.setattr(ce, "_create", fail_create)
    tg = type("Tg", (), {"_session": object(), "_token": "t"})()
    try:
        assert asyncio.run(ce.emoji_map(tg)) == {}
        assert asyncio.run(ce.emoji_map(type("Fake", (), {})())) == {}
    finally:
        ce._STATE.update(map=None, failed_at=0.0)


def test_ai_is_told_to_use_the_set():
    for e in ("📊", "🚀", "🔥"):
        assert e in pf.MARKUP_GUIDE


def test_titles_get_set_emoji_even_when_ai_forgot():
    """27.12: ИИ-пост в Society вышел совсем без эмодзи — модель их не поставила.
    Бот ставит значок из набора сам: по смыслу, иначе значок раздела."""
    title, body = ce.ensure_emoji("ЗАЧЕМ НУЖНО ЗАПОЛНИТЬ ПРОФИЛЬ /ME",
                                  "Вступление.\n\n## Как вас ищут партнёры\nТекст\n\n## 🚀 Уже есть\nx\n\n## Пишите в комментариях",
                                  "💬")
    assert title == "🤝 ЗАЧЕМ НУЖНО ЗАПОЛНИТЬ ПРОФИЛЬ /ME"
    assert "## 💼 Как вас ищут партнёры" in body and "## 🚀 Уже есть" in body
    assert "## 💬 Пишите в комментариях" in body
    assert ce.ensure_emoji("Просто текст", "", "💬")[0] == "💬 Просто текст"
    assert ce.ensure_emoji("Просто текст", "", "🧭")[0] == "🔥 Просто текст"
    # Идемпотентно: второй проход ничего не добавляет.
    assert ce.ensure_emoji(title, body, "💬") == (title, body)
    out = ce.with_custom_emoji(pf.build_attempts(title, body), {"🤝": "5"})
    assert out[0][2]["rich_message"]["html"].startswith('<h1><tg-emoji emoji-id="5">🤝</tg-emoji> ЗАЧЕМ')


def test_old_art_is_replaced_in_the_same_set(monkeypatch):
    """27.12: значки вышли мельче соседних наборов — перерисовали во весь квадрат.
    Набор у владельца уже добавлен, поэтому заменяем рисунки на месте, а не
    создаём новый набор."""
    from services import bot_api
    ce._STATE.update(map=None, failed_at=0.0)
    state = {"title": "Infragram"}
    every = [{"emoji": it["emoji"], "custom_emoji_id": f"c{i}", "file_id": f"f{i}"}
             for i, it in enumerate(ce.pack())]
    replaced, calls = [], []

    async def fake_call(_s, _t, method, **p):
        calls.append(method)
        if method == "getMe":
            return {"ok": True, "result": {"username": "MEXAHI3MBOT"}}
        if method == "getStickerSet":
            return {"ok": True, "result": {"title": state["title"], "stickers": every}}
        if method == "setStickerSetTitle":
            state["title"] = p["title"]
            return {"ok": True, "result": True}
        raise AssertionError(method)

    async def fake_upload(_s, _t, owner, name, it, method="addStickerToSet", old_sticker=""):
        replaced.append((method, it["key"], old_sticker))
        return True

    monkeypatch.setattr(bot_api, "_call", fake_call)
    monkeypatch.setattr(ce, "_upload", fake_upload)
    monkeypatch.setattr("config.ADMIN_IDS", [42], raising=False)
    tg = type("Tg", (), {"_session": object(), "_token": "t"})()
    try:
        assert asyncio.run(ce.emoji_map(tg))
        assert len(replaced) == len(ce.pack())
        assert {m for m, _k, _o in replaced} == {"replaceStickerInSet"}
        assert replaced[0][2] == "f0" and state["title"] == ce.TITLE
        ce._STATE.update(map=None, failed_at=0.0)
        replaced.clear()
        asyncio.run(ce.emoji_map(tg))
        assert replaced == []                     # новая версия — второй раз не трогаем
    finally:
        ce._STATE.update(map=None, failed_at=0.0)
