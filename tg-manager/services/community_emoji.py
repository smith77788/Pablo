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
TITLE = "Infragram"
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
        result = _emoji_map(got.get("result") or {}) if got.get("ok") else {}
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
