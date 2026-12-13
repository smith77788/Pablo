"""Публичная карточка t.me/… как доказательство для модуля Жалоб.

Парсим **страницу превью** (https://t.me/username), а не закрытый API:
отображаемое имя, описание, охват/подписчики и аватарка. Это метаданные
публичной карточки — то, что видит любой; сам материал нарушения не
скачиваем (кроме аватарки как иллюстрации профиля для письма).

HTTP — aiohttp (уже в продукте). Разбор — html.parser из stdlib.
"""
from __future__ import annotations

import asyncio
import re
from html.parser import HTMLParser
from typing import Any, Optional

import aiohttp

_TME_RE = re.compile(
    r"^(?:https?://)?t\.me/(?:s/)?([A-Za-z][A-Za-z0-9_]{2,63})",
    re.I,
)

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en,ru;q=0.8",
}


class _CardParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._want: str | None = None
        self._buf: list[str] = []
        self.display_name = ""
        self.description = ""
        self.extra = ""
        self.avatar_url = ""

    def handle_starttag(self, tag: str, attrs: list) -> None:
        ad = dict(attrs)
        cls = str(ad.get("class") or "")
        if tag == "div" and "tgme_page_title" in cls:
            self._want = "title"
            self._buf = []
        elif tag == "div" and "tgme_page_description" in cls:
            self._want = "desc"
            self._buf = []
        elif tag == "div" and "tgme_page_extra" in cls:
            self._want = "extra"
            self._buf = []
        elif tag == "img" and "tgme_page_photo_image" in cls:
            src = ad.get("src")
            if src:
                self.avatar_url = str(src)

    def handle_endtag(self, tag: str) -> None:
        if self._want and tag == "div":
            text = " ".join("".join(self._buf).split())
            if self._want == "title":
                self.display_name = text
            elif self._want == "desc":
                self.description = text
            elif self._want == "extra":
                self.extra = text
            self._want = None
            self._buf = []

    def handle_data(self, data: str) -> None:
        if self._want:
            self._buf.append(data)


def parse_tme_username(url: str) -> str:
    m = _TME_RE.match(str(url or "").strip())
    return m.group(1) if m else ""


async def fetch_tg_card(url: str, *, timeout_s: float = 12.0) -> dict[str, Any]:
    """Публичные поля карточки t.me + сырые байты аватарки (или None).

    Ошибки сети/парсинга не поднимают: карточка — вспомогательное
    доказательство, жалоба без неё остаётся валидной.
    """
    username = parse_tme_username(url)
    out: dict[str, Any] = {
        "username": username,
        "url": f"https://t.me/{username}" if username else "",
        "display_name": "",
        "description": "",
        "extra": "",
        "avatar": None,
        "fetched": False,
    }
    if not username:
        return out
    try:
        async with aiohttp.ClientSession(headers=_HEADERS) as sess:
            async with sess.get(out["url"], timeout=aiohttp.ClientTimeout(total=timeout_s)) as resp:
                if resp.status != 200:
                    return out
                html = await resp.text()
            p = _CardParser()
            p.feed(html)
            out["display_name"] = p.display_name or username
            out["description"] = p.description
            out["extra"] = p.extra
            out["fetched"] = True
            if p.avatar_url:
                try:
                    async with sess.get(p.avatar_url,
                                        timeout=aiohttp.ClientTimeout(total=timeout_s)) as img:
                        if img.status == 200:
                            out["avatar"] = await img.read()
                except Exception:
                    pass
    except Exception:
        return out
    return out


def card_summary_lines(card: dict[str, Any]) -> list[str]:
    """Строки для письма: только публичные поля карточки."""
    if not card or not card.get("fetched"):
        return ["(карточка t.me не получена — используйте ссылки из доказательств)"]
    lines = [
        f"Profile URL: {card.get('url') or ''}",
        f"Display name: {card.get('display_name') or ''}",
        f"Username: @{card.get('username') or ''}",
    ]
    if card.get("description"):
        lines.append(f"Public description: {card['description']}")
    if card.get("extra"):
        lines.append(f"Public reach / status: {card['extra']}")
    return lines
