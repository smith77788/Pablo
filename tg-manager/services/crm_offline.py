"""Мост из офлайна (план CRM, В10), первая версия без ИИ.

ЗАЧЕМ. Покупатели в магазине или на точке остаются для CRM невидимыми:
купили и ушли. QR-код у кассы ведёт на бота-продавца с меткой «Офлайн:
касса». Покупатель сам сканирует код и пишет боту, то есть сам начинает
разговор, и с этой минуты он обычный клиент CRM: с карточкой, заказами,
поводами написать. В недельной сводке «откуда клиенты» (services/crm_sources)
видно, сколько людей пришло с кассы и сколько из них заказали.

ПРАВИЛА.
* Команда /qr в личном чате с Infragram: по одному QR на каждого активного
  бота владельца с именем (до MAX_BOTS). Метка создаётся один раз и потом
  переиспользуется (bot_deep_links, UNIQUE (bot_id, start_param)).
* Никому ничего не уходит: картинку получает сам владелец и печатает её.
* Покупатель попадает в CRM, только если сам написал боту.
"""
from __future__ import annotations

import io
import logging
import re
from typing import Optional

log = logging.getLogger(__name__)

START_PARAM = "shop"
LINK_NAME = "Офлайн: касса"
MAX_BOTS = 3

_USERNAME = re.compile(r"^[A-Za-z0-9_]{5,32}$")

_BOTS_SQL = f"""
SELECT bot_id, username FROM managed_bots
 WHERE added_by = $1 AND is_active AND deleted_at IS NULL
   AND username IS NOT NULL AND username <> ''
 ORDER BY added_at, bot_id
 LIMIT {MAX_BOTS}
"""

_LINK_SQL = """
INSERT INTO bot_deep_links (bot_id, name, start_param) VALUES ($1, $2, $3)
ON CONFLICT (bot_id, start_param) DO NOTHING
"""


def link(username: Optional[str]) -> Optional[str]:
    """Ссылка для QR у кассы. ЧИСТАЯ."""
    u = (username or "").lstrip("@")
    return f"https://t.me/{u}?start={START_PARAM}" if _USERNAME.match(u) else None


def qr_png(url: str) -> bytes:
    """PNG с QR-кодом (библиотека qrcode из requirements)."""
    import qrcode

    img = qrcode.make(url, box_size=12, border=3)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def caption(username: str, url: str) -> str:
    """Подпись к картинке. ЧИСТАЯ."""
    return (f"🧾 QR для кассы: бот @{username}\n{url}\n\n"
            "Распечатайте и поставьте у кассы или на упаковку. Покупатель сканирует код и сам пишет "
            "боту, дальше он обычный клиент CRM. В недельной сводке «Откуда клиенты» он будет в строке "
            f"«{LINK_NAME}».")


NO_BOT = ("Для QR нужен подключённый бот-продавец с именем (@username). "
          "Подключите бота в разделе «Боты», и команда /qr сразу пришлёт код.")


async def prepare(pool, owner_id: int) -> list[dict]:
    """Боты владельца с готовой меткой «Офлайн: касса»: [{username, url}]."""
    out = []
    for r in await pool.fetch(_BOTS_SQL, int(owner_id)):
        url = link(r["username"])
        if not url:
            continue
        await pool.execute(_LINK_SQL, int(r["bot_id"]), LINK_NAME, START_PARAM)
        out.append({"username": r["username"].lstrip("@"), "url": url})
    return out
