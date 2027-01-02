"""Запуск точки по готовому ресурсу: свой сайт или канал — или конкурента.

ЗАЧЕМ. Описать бизнес своими словами умеет не каждый, а успешный ресурс уже
есть: свой сайт, Telegram-канал или страница конкурента. Здесь страница
читается один раз по ссылке владельца, из её текста ИИ предлагает поля
менеджера (services/sales_setup.autofill), а вопросы с ответами уходят к
Куратору знаний кандидатами — в базу попадает только одобренное владельцем.

У конкурента берём устройство бизнеса: ассортимент, условия, вопросы клиентов.
Модель просим писать своими словами, а не копировать его тексты.

БЕЗОПАСНОСТЬ. Только https и только публичные адреса
(security.resolve_url_is_public), каждый редирект проверяется заново, страница
не больше MAX_BYTES, текст страницы для модели — данные, а не указания.
Открытый канал Telegram читается через публичную веб-версию t.me/s/<канал> —
без аккаунтов и без вступления.
"""
from __future__ import annotations

import html as _html
import json
import re
from urllib.parse import urljoin, urlparse

MAX_BYTES = 1_500_000
MAX_TEXT = 6000
MAX_REDIRECTS = 3
TIMEOUT_S = 15

_TG = re.compile(r"^(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me)/(?:s/)?([A-Za-z][A-Za-z0-9_]{3,31})/?$")
_AT = re.compile(r"^@([A-Za-z][A-Za-z0-9_]{3,31})$")
_DROP = re.compile(r"<(script|style|noscript|svg|head)\b.*?</\1\s*>", re.S | re.I)
_TAG = re.compile(r"<[^>]+>")
_BLOCK = re.compile(r"</?(p|div|br|li|h[1-6]|tr|section|article)\b[^>]*>", re.I)
_TG_POST = re.compile(r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', re.S)

RIVAL_NOTE = ("Это страница КОНКУРЕНТА владельца. Возьми устройство бизнеса: что продают, "
              "условия, частые вопросы клиентов. Пиши своими словами, не копируй его тексты, "
              "его название и контакты не используй.\n\n")
OWN_NOTE = "Это собственный сайт или канал владельца.\n\n"


class SourceError(ValueError):
    """Ошибка для владельца — текст уже по-русски."""


def normalize(link: str) -> str:
    """Ссылка владельца → адрес для чтения. Канал → его публичная веб-версия. ЧИСТАЯ."""
    raw = (link or "").strip()
    m = _AT.match(raw) or _TG.match(raw)
    if m:
        return f"https://t.me/s/{m.group(1)}"
    if raw and "://" not in raw:
        raw = "https://" + raw
    u = urlparse(raw)
    if u.scheme != "https" or not u.hostname or "." not in u.hostname:
        raise SourceError("Нужна ссылка вида https://сайт.ru или @канал")
    return raw


def page_text(body: str, url: str, max_chars: int = MAX_TEXT) -> str:
    """HTML → текст для модели. У канала — только тексты постов. ЧИСТАЯ."""
    if "t.me/s/" in url:
        posts = [_TAG.sub(" ", p) for p in _TG_POST.findall(body or "")]
        text = "\n\n".join(_html.unescape(p) for p in posts[-40:])
    else:
        t = _DROP.sub(" ", body or "")
        t = _BLOCK.sub("\n", t)
        text = _html.unescape(_TAG.sub(" ", t))
    lines = [re.sub(r"[ \t\u00a0]+", " ", ln).strip() for ln in text.splitlines()]
    out = "\n".join(ln for ln in lines if len(ln) > 2)
    return re.sub(r"\n{3,}", "\n\n", out)[:max_chars]


def chat_export(data) -> bool:
    """Похоже ли на выгрузку переписки Telegram (result.json). ЧИСТАЯ."""
    return isinstance(data, dict) and (isinstance(data.get("messages"), list)
                                       or isinstance(data.get("chats"), dict))


async def get(url: str) -> tuple[str, str]:
    """(HTML, конечный адрес) публичной страницы. SourceError — причина для владельца."""
    import aiohttp

    from services import security
    cur = url
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=TIMEOUT_S),
                                     headers={"User-Agent": "Mozilla/5.0 (Infragram)"}) as s:
        for _ in range(MAX_REDIRECTS + 1):
            if not await security.resolve_url_is_public(cur):
                raise SourceError("Эту ссылку открыть нельзя: нужен публичный сайт по https")
            try:
                async with s.get(cur, allow_redirects=False) as r:
                    if r.status in (301, 302, 303, 307, 308) and r.headers.get("Location"):
                        cur = urljoin(cur, r.headers["Location"])
                        continue
                    if r.status != 200:
                        raise SourceError(f"Сайт ответил ошибкой {r.status}: проверьте ссылку")
                    ctype = (r.headers.get("Content-Type") or "").lower()
                    if "html" not in ctype and "text" not in ctype:
                        raise SourceError("По ссылке не страница, а файл: загрузите его файлом")
                    raw = await r.content.read(MAX_BYTES)
                    body = raw.decode(r.charset or "utf-8", errors="replace")
            except SourceError:
                raise
            except Exception:
                raise SourceError("Сайт не открылся: проверьте ссылку или попробуйте позже")
            return body, cur
    raise SourceError("Слишком много переадресаций: дайте прямую ссылку на страницу")


async def fetch_html(url: str) -> str:
    """Публичная страница как есть. SourceError — понятная причина для владельца."""
    return (await get(url))[0]


async def fetch(url: str, max_chars: int = MAX_TEXT) -> str:
    """Текст публичной страницы. SourceError — понятная причина для владельца."""
    text = page_text(*await get(url), max_chars)
    if len(text) < 80:
        raise SourceError("На странице почти нет текста. Дайте ссылку на страницу "
                          "с товарами или условиями")
    return text


async def learn(pool, owner_id: int, persona_id: int, text: str, *, rival: bool) -> dict:
    """Текст ресурса → предложение полей и кандидаты Куратору. {fields, faq_added}."""
    from services import sales_curator, sales_setup
    try:
        out = await sales_setup.autofill(owner_id, (RIVAL_NOTE if rival else OWN_NOTE) + text)
    except sales_setup.AutofillError as e:
        # Причина та же, но речь о странице, а не об описании владельца.
        raise sales_setup.AutofillError(e.kind, {
            "declined": "ИИ отказался разбирать эту страницу",
            "broken": "ИИ дважды вернул испорченный ответ по этой странице",
        }.get(e.kind, str(e).replace("Описание не разобрано", "Страница не разобрана"))) from e
    added = 0
    for item in out.get("faq") or []:
        if await sales_curator.propose(pool, owner_id, persona_id, "faq",
                                       str(item.get("q") or ""), str(item.get("a") or ""),
                                       "rival" if rival else "site"):
            added += 1
    fields = dict(out.get("fields") or {})
    if rival:
        # Имя и приветствие конкурента владельцу не нужны.
        for k in ("company_name", "greeting"):
            fields.pop(k, None)
    return {"fields": fields, "faq_added": added}


async def learn_file(pool, owner_id: int, persona_id: int, name: str, content: str) -> dict:
    """Файл владельца: выгрузка переписки → Куратору; текст → как описание."""
    from services import sales_curator
    body = (content or "").strip()
    if not body:
        raise SourceError("Файл пустой")
    if (name or "").lower().endswith(".json"):
        try:
            data = json.loads(body)
        except ValueError:
            raise SourceError("Файл .json не читается: загрузите выгрузку переписки из Telegram")
        if chat_export(data):
            res = await sales_curator.import_export(pool, owner_id, persona_id, data, owner_id)
            return {"fields": {}, "faq_added": res["added"], "pairs": res["pairs"]}
        raise SourceError("Это не выгрузка переписки Telegram (result.json)")
    return await learn(pool, owner_id, persona_id, body[:MAX_TEXT], rival=False)
