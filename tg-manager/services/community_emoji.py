"""Свои эмодзи Infragram в ИИ-постах сообществ.

Владелец попросил вместо обычных эмодзи «объёмные объекты» в стиле
Infragram. Набор — 100×100 WEBP в deploy/emoji (рисует
deploy/emoji/render_infragram_emoji.py), к каждой картинке привязан обычный
эмодзи: 📊 → «Рынок», 🤖 → «Боты» и т. д.

Как это работает:
  • набор создаёт основной бот (createNewStickerSet, custom_emoji) на имя
    первого администратора платформы из ADMIN_IDS — один раз; дальше его
    только читаем (getStickerSet);
  • при публикации ИИ-поста обычные эмодзи из набора в тексте заменяются на
    <tg-emoji>, а исходный эмодзи остаётся внутри тега запасным вариантом.

Ограничение Telegram (Bot API 9.4): бот ставит свои эмодзи в сообщения, только
если у его владельца есть Telegram Premium. Поэтому сначала уходит вариант со
своими эмодзи, а если Telegram его отклонил — тот же пост с обычными.
Без набора (не создан, нет ADMIN_IDS, Telegram отказал) пост уходит как раньше.
"""
from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

PACK_DIR = Path(__file__).resolve().parent.parent / "deploy" / "emoji"
# Название набора — заодно метка версии рисунков. Сменили рисунки — меняем
# название: бот заменит значки в уже созданном наборе (replaceStickerInSet),
# и владельцу не нужно добавлять набор заново. 27.12: значки во весь квадрат.
TITLE = "Infragram 3D"
RETRY_AFTER = 3600          # после отказа создать набор — не чаще раза в час

# Процесс-локальный кэш: карта «эмодзи → id» живёт до перезапуска; расхождение
# между процессами безопасно (в худшем случае пост уйдёт с обычными эмодзи).
_STATE: dict[str, Any] = {"map": None, "failed_at": 0.0}


def pack() -> list[dict[str, Any]]:
    return json.loads((PACK_DIR / "infragram_emoji.json").read_text(encoding="utf-8"))


def set_name(bot_username: str) -> str:
    return f"infragram_by_{bot_username}".lower()


def _bare(e: str) -> str:
    return (e or "").replace("\ufe0f", "")


def _emoji_map(sticker_set: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for st in sticker_set.get("stickers") or []:
        e, cid = _bare(st.get("emoji") or ""), st.get("custom_emoji_id")
        if e and cid:
            out.setdefault(e, cid)
    return out


async def _create(session, token: str, owner_id: int, name: str) -> None:
    import aiohttp

    from services import bot_api
    items = pack()
    form = aiohttp.FormData()
    form.add_field("user_id", str(owner_id))
    form.add_field("name", name)
    form.add_field("title", TITLE)
    form.add_field("sticker_type", "custom_emoji")
    form.add_field("stickers", json.dumps([
        {"sticker": f"attach://e{i}", "format": "static", "emoji_list": [it["emoji"]]}
        for i, it in enumerate(items)], ensure_ascii=False))
    for i, it in enumerate(items):
        form.add_field(f"e{i}", (PACK_DIR / f"{it['key']}.webp").read_bytes(),
                       filename=f"{it['key']}.webp", content_type="image/webp")
    async with session.post(bot_api.api_url(token, "createNewStickerSet"), data=form,
                            timeout=aiohttp.ClientTimeout(total=60)) as resp:
        data = await resp.json(content_type=None)
    if not (isinstance(data, dict) and data.get("ok")):
        raise RuntimeError(str((data or {}).get("description") or "createNewStickerSet не прошёл"))


async def _upload(session, token: str, owner_id: int, name: str, it: dict[str, Any],
                  method: str = "addStickerToSet", old_sticker: str = "") -> bool:
    import aiohttp

    from services import bot_api
    form = aiohttp.FormData()
    form.add_field("user_id", str(owner_id))
    form.add_field("name", name)
    if old_sticker:
        form.add_field("old_sticker", old_sticker)
    form.add_field("sticker", json.dumps({"sticker": "attach://e0", "format": "static",
                                          "emoji_list": [it["emoji"]]}, ensure_ascii=False))
    form.add_field("e0", (PACK_DIR / f"{it['key']}.webp").read_bytes(),
                   filename=f"{it['key']}.webp", content_type="image/webp")
    try:
        async with session.post(bot_api.api_url(token, method), data=form,
                                timeout=aiohttp.ClientTimeout(total=30)) as resp:
            data = await resp.json(content_type=None)
        if isinstance(data, dict) and data.get("ok"):
            return True
        log.info("community_emoji: %s не загружен (%s): %s", it["key"], method,
                 (data or {}).get("description"))
    except Exception as exc:  # noqa: BLE001 — без нового значка набор всё равно работает
        log.info("community_emoji: %s не загружен (%s, %s)", it["key"], method, type(exc).__name__)
    return False


async def _add(session, token: str, owner_id: int, name: str, it: dict[str, Any]) -> None:
    await _upload(session, token, owner_id, name, it)


async def _refresh_art(session, token: str, owner_id: int, name: str, sticker_set: dict[str, Any]) -> None:
    """Набор с рисунками прошлой версии: заменяем каждый значок на месте, затем ставим новое название."""
    from services import bot_api
    by_emoji = {_bare(it["emoji"]): it for it in pack()}
    ok = True
    for st in sticker_set.get("stickers") or []:
        it = by_emoji.get(_bare(st.get("emoji") or ""))
        if it and st.get("file_id"):
            ok = await _upload(session, token, owner_id, name, it, "replaceStickerInSet",
                               st["file_id"]) and ok
    if ok:
        await bot_api._call(session, token, "setStickerSetTitle", name=name, title=TITLE)


async def emoji_map(tg: Any) -> dict[str, str]:
    """Карта «обычный эмодзи → id своего эмодзи». Пусто — набора нет."""
    if _STATE["map"] is not None:
        return _STATE["map"]
    if time.monotonic() - _STATE["failed_at"] < RETRY_AFTER and _STATE["failed_at"]:
        return {}
    session, token = getattr(tg, "_session", None), getattr(tg, "_token", None)
    if session is None or not token:
        return {}
    try:
        from config import ADMIN_IDS
        from services import bot_api
        me = await bot_api._call(session, token, "getMe")
        username = ((me or {}).get("result") or {}).get("username") or ""
        if not username:
            raise RuntimeError("getMe без username")
        name = set_name(username)
        got = await bot_api._call(session, token, "getStickerSet", name=name)
        if not got.get("ok"):
            if not ADMIN_IDS:
                raise RuntimeError("нет ADMIN_IDS — некому создать набор")
            await _create(session, token, int(ADMIN_IDS[0]), name)
            got = await bot_api._call(session, token, "getStickerSet", name=name)
        if got.get("ok") and (got.get("result") or {}).get("title") != TITLE and ADMIN_IDS:
            await _refresh_art(session, token, int(ADMIN_IDS[0]), name, got.get("result") or {})
            got = await bot_api._call(session, token, "getStickerSet", name=name)
        result = _emoji_map(got.get("result") or {}) if got.get("ok") else {}
        missing = [it for it in pack() if _bare(it["emoji"]) not in result]
        if result and missing and ADMIN_IDS:
            # В наборе ещё нет новых значков (набор создан раньше) — дорисовываем.
            for it in missing:
                await _add(session, token, int(ADMIN_IDS[0]), name, it)
            got = await bot_api._call(session, token, "getStickerSet", name=name)
            result = _emoji_map(got.get("result") or {}) if got.get("ok") else result
        if not result:
            raise RuntimeError("набор пуст или не прочитан")
        _STATE["map"] = result
        return result
    except Exception as exc:  # noqa: BLE001 — свои эмодзи необязательны
        _STATE["failed_at"] = time.monotonic()
        log.warning("community_emoji: набор недоступен (%s), посты уходят с обычными эмодзи", exc)
        return {}


_TAG = re.compile(r"(<[^>]*>)")


def decorate_html(text: str, emap: dict[str, str]) -> str:
    """Обычные эмодзи из набора в тексте HTML → <tg-emoji>. Внутри тегов и
    внутри кнопок (<tg-button>…</tg-button>) ничего не меняется."""
    if not emap or not text:
        return text
    rx = re.compile("(" + "|".join(re.escape(e) for e in sorted(emap, key=len, reverse=True)) + ")\ufe0f?")
    out, in_button = [], 0
    for part in _TAG.split(text):
        if part.startswith("<"):
            low = part.lower()
            if low.startswith("<tg-button"):
                in_button += 1
            elif low.startswith("</tg-button"):
                in_button = max(0, in_button - 1)
            out.append(part)
        elif in_button:
            out.append(part)
        else:
            out.append(rx.sub(lambda m: f'<tg-emoji emoji-id="{emap[m.group(1)]}">{m.group(0)}</tg-emoji>', part))
    return "".join(out)


def with_custom_emoji(attempts: list[tuple[str, str, dict[str, Any]]],
                      emap: dict[str, str]) -> list[tuple[str, str, dict[str, Any]]]:
    """Варианты отправки: сначала со своими эмодзи (rich, затем HTML), потом
    прежние. Если Telegram отклонил свои эмодзи, следующий вариант — обычный."""
    if not emap:
        return attempts
    extra: list[tuple[str, str, dict[str, Any]]] = []
    for method, kind, params in attempts:
        if kind == "rich":
            html = params["rich_message"]["html"]
            new = decorate_html(html, emap)
            if new != html:
                extra.append((method, "rich+emoji", {**params, "rich_message": {**params["rich_message"], "html": new}}))
        elif kind == "html":
            new = decorate_html(params["text"], emap)
            if new != params["text"]:
                extra.append((method, "html+emoji", {**params, "text": new}))
    if not extra:
        return attempts
    # Порядок: rich+emoji, rich, html+emoji, html, plain — лучший вид первым.
    out: list[tuple[str, str, dict[str, Any]]] = []
    for a in attempts:
        out += [x for x in extra if x[1] == a[1] + "+emoji"] + [a]
    return out


# ── Эмодзи в заголовках, даже если ИИ их не поставил ─────────────────────────
# 27.12 владелец увидел ИИ-пост совсем без эмодзи: модель не выполнила просьбу
# начать заголовки значком. Бот ставит значок сам — по смыслу строки, иначе
# значок раздела, иначе общий.
_KEYWORDS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("рын", "цен", "спрос", "реклам", "трафик"), "📊"),
    (("рост", "кейс", "результат", "цифр", "статист"), "📈"),
    (("деньг", "доход", "заработ", "оплат", "прибыл", "бюджет"), "💰"),
    (("сделк", "партн", "контракт", "заказчик", "подрядчик"), "💼"),
    (("бот",), "🤖"),
    (("инструмент", "настрой", "автомат", "сервис"), "⚙"),
    (("покуп", "маркет", "магазин", "товар", "продаж"), "🛒"),
    (("запуск", "старт", "начать", "начн"), "🚀"),
    (("иде", "совет", "лайфхак", "фишк"), "💡"),
    (("итог", "вывод", "чек-лист", "чеклист", "готов"), "✅"),
    (("безопас", "риск", "защит", "бан", "блокир", "ошибк"), "🛡"),
    (("новост", "анонс", "обновлен"), "📢"),
    (("поиск", "найт", "ищ", "находи"), "🔍"),
    (("дат", "событ", "встреч", "вебинар", "эфир"), "📅"),
    (("материал", "гайд", "инструкц", "шаг"), "📚"),
    (("знаком", "представ", "нетворк", "профил", "довер"), "🤝"),
    (("обсужд", "вопрос", "мнени", "комментар", "пишите"), "💬"),
    (("знан", "разбер", "почему", "зачем", "как "), "🧠"),
)


def _pack_emoji() -> set[str]:
    return {_bare(it["emoji"]) for it in pack()}


def _starts_with_emoji(s: str) -> bool:
    import unicodedata
    ch = (s or "").lstrip()[:1]
    return bool(ch) and (unicodedata.category(ch) == "So" or _bare(ch) in _pack_emoji())


def pick(text: str, default: str) -> str:
    low = (text or "").lower()
    for words, emoji in _KEYWORDS:
        # Слово, а не кусок слова: «просто» — не «рост».
        if any(re.search(r"(?<![а-яёa-z])" + re.escape(w.strip()), low) for w in words):
            return emoji
    return default


def ensure_emoji(title: str, body: str, section_emoji: str = "") -> tuple[str, str]:
    """Заголовок и подзаголовки «## …» без значка получают эмодзи из набора."""
    own = _pack_emoji()
    fallback = _bare(section_emoji) if _bare(section_emoji) in own else "🔥"
    if title and not _starts_with_emoji(title):
        title = f"{pick(title, fallback)} {title}"
    lines = []
    for line in (body or "").split("\n"):
        m = re.match(r"^(#{1,6}\s+)(.*)$", line)
        if m and m.group(2).strip() and not _starts_with_emoji(m.group(2)):
            line = f"{m.group(1)}{pick(m.group(2), '📌')} {m.group(2)}"
        lines.append(line)
    return title, "\n".join(lines)


def section_emoji(cfg: dict[str, Any], key: str) -> str:
    for s in (cfg or {}).get("sections") or []:
        if s.get("key") == key:
            return s.get("emoji") or ""
    return ""
