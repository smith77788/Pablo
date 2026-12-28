"""«Спросить у своих»: выбор делают вместе, а продавец узнаёт итог (изобретение №6).

Боль. Покупку обуви, коляски, подарка редко решают в одиночку: человек скидывает
друзьям скриншоты, собирает мнения в переписке и возвращается к продавцу через
день — если возвращается. Продавец всё это время не знает, жив ли интерес.

Что делает. Покупатель отмечает 2–3 варианта у продавца кнопкой «Спросить у
своих», добавляет бота в чат друзей одной ссылкой — и там появляется АНОНИМНЫЙ
опрос с фото вариантов. Как только опрос закрывают, итог уходит и покупателю, и
продавцу: «выбрали вариант X, столько-то голосов». Продавец отвечает уже по
выбранному.

Границы, намеренно узкие:
  * бот пишет в чат друзей ровно один раз — сам опрос. Ни приветствий, ни
    напоминаний, ни рекламы: это чужой чат, нас туда позвали на одно дело;
  * опрос анонимный: продавцу уходит только итог, без имён голосовавших;
  * итог продавцу отправляется один раз (`notified_at`);
  * в подборке 2–3 варианта: один не голосование, больше четырёх — каша;
  * фото варианта кладём в опрос, только если у товара фото ссылкой. Загруженный
    файл в опрос не отправляем — опрос не должен ждать выгрузки, а вариант без
    картинки понятнее варианта, который не отправился.
"""
from __future__ import annotations

import html
import json
import logging

log = logging.getLogger(__name__)

MIN_OPTIONS = 2
MAX_OPTIONS = 4
QUESTION = "Что брать?"
#: Метод с медиа в вариантах есть не у каждой версии Bot API: пробуем один раз.
_NO_MEDIA: set[int] = set()   # CACHE-разряд: подсказка на процесс, пересборка безвредна

DRAFT, OPEN, CLOSED = "draft", "open", "closed"


def option_text(product: dict) -> str:
    """Вариант опроса: название и цена, без HTML. ЧИСТАЯ.

    Варианты опроса Telegram показывает как обычный текст, поэтому разметки
    здесь нет намеренно, а длина урезана до предела варианта.
    """
    from services.bot_sales_persona import format_price
    name = str(product.get("name") or "").strip()[:60]
    if product.get("disclose_prices", True) and int(product.get("price_cents") or 0) > 0:
        return f"{name} — {format_price(int(product['price_cents']), product.get('currency') or 'USD')}"[:100]
    return name[:100]


def option_media(product: dict) -> str:
    """Ссылка на фото варианта или '' (загруженный файл в опрос не кладём). ЧИСТАЯ."""
    from services import sales_photos
    photo = sales_photos.photo_of(product)
    return photo if photo and photo != sales_photos.UPLOADED else ""


def poll_payload(products: list[dict], *, with_media: bool = True) -> dict | None:
    """Опрос для чата друзей. ЧИСТАЯ. None — голосовать не из чего."""
    items = [p for p in (products or []) if str(p.get("name") or "").strip()][:MAX_OPTIONS]
    if len(items) < MIN_OPTIONS:
        return None
    options = []
    for p in items:
        opt: dict = {"text": option_text(p)}
        media = option_media(p) if with_media else ""
        if media:
            opt["media"] = {"type": "photo", "media": media}
        options.append(opt)
    return {"question": QUESTION, "options": options, "is_anonymous": True,
            "allows_multiple_answers": False}


def winner_of(product_ids: list[int], counts: list[int]) -> tuple[int, int, int] | None:
    """(товар, его голоса, всего голосов). ЧИСТАЯ. None — голосов нет или ничья.

    Ничья — это не выбор: продавцу честнее сказать, что друзья не сошлись, чем
    назвать «победителем» первый вариант по порядку.
    """
    ids = [int(i) for i in (product_ids or [])]
    got = [int(c or 0) for c in (counts or [])][:len(ids)]
    if not ids or not got or sum(got) == 0:
        return None
    best = max(got)
    if got.count(best) > 1:
        return None
    return ids[got.index(best)], best, sum(got)


def buyer_text(products: list[dict], counts: list[int]) -> str:
    """Итог для покупателя (HTML). ЧИСТАЯ."""
    ids = [int(p["id"]) for p in products]
    won = winner_of(ids, counts)
    lines = ["👥 <b>Ваши проголосовали</b>", ""]
    for p, c in zip(products, list(counts) + [0] * len(products)):
        mark = "✅ " if won and int(p["id"]) == won[0] else "• "
        lines.append(f"{mark}{html.escape(option_text(p))} — {int(c or 0)}")
    lines.append("")
    if not won:
        lines.append("Единого мнения нет — выбор за вами.")
    else:
        lines.append("Продавец уже знает итог и ответит по выбранному.")
    return "\n".join(lines)


def seller_text(products: list[dict], counts: list[int], buyer: dict | None = None) -> str:
    """Итог для продавца (HTML). ЧИСТАЯ. Имён голосовавших здесь нет намеренно."""
    ids = [int(p["id"]) for p in products]
    won = winner_of(ids, counts)
    who = ""
    if buyer:
        name = str(buyer.get("first_name") or "").strip()
        user = str(buyer.get("username") or "").strip()
        who = (" · " + html.escape(name[:40]) if name else "") + (f" · @{html.escape(user[:32])}" if user else "")
    head = f"👥 <b>Клиент спросил у своих</b>{who}"
    if not won:
        return (head + "\n\nДрузья не сошлись: голоса разделились поровну. "
                "Клиент выбирает сам — стоит помочь сравнением.")
    pid, best, total = won
    name = next((p["name"] for p in products if int(p["id"]) == pid), "")
    return (head + f"\n\nВыбрали: <b>{html.escape(str(name)[:60])}</b> — {best} из {total} голосов.\n"
            "Ответьте по выбранному варианту: решение у клиента уже принято.")


def group_link(bot_username: str, vote_id: int) -> str:
    """Ссылка «добавить бота в чат друзей и задать вопрос». ЧИСТАЯ."""
    return f"https://t.me/{bot_username}?startgroup=ask{int(vote_id)}"


def parse_group_param(param: str) -> int:
    """«ask12» → 12. ЧИСТАЯ. 0 — не наша ссылка."""
    tail = (param or "")[3:]
    if (param or "").startswith("ask") and tail.isdecimal() and tail.isascii() and len(tail) < 19:
        return int(tail)
    return 0


# ── хранение ────────────────────────────────────────────────────────────────

async def add_product(pool, buyer_chat_id: int, bot_id: int, product_id: int) -> dict:
    """Положить вариант в подборку покупателя. Возвращает подборку.

    Повтор того же товара убирает его: та же кнопка и добавляет, и снимает.
    """
    row = await pool.fetchrow(
        """SELECT id, product_ids FROM ask_friends_votes
            WHERE buyer_chat_id=$1 AND bot_id=$2 AND status=$3
            ORDER BY id DESC LIMIT 1""",
        int(buyer_chat_id), int(bot_id), DRAFT)
    ids = [int(i) for i in (row["product_ids"] if row else [])]
    pid = int(product_id)
    if pid in ids:
        ids = [i for i in ids if i != pid]
    elif len(ids) < MAX_OPTIONS:
        ids.append(pid)
    if row:
        out = await pool.fetchrow(
            """UPDATE ask_friends_votes SET product_ids=$2, updated_at=now()
                WHERE id=$1 RETURNING id, product_ids, status""", int(row["id"]), ids)
    else:
        out = await pool.fetchrow(
            """INSERT INTO ask_friends_votes(buyer_chat_id, bot_id, product_ids)
               VALUES($1,$2,$3) RETURNING id, product_ids, status""",
            int(buyer_chat_id), int(bot_id), ids)
    return dict(out)


async def draft(pool, buyer_chat_id: int, bot_id: int) -> dict | None:
    row = await pool.fetchrow(
        """SELECT id, product_ids, status FROM ask_friends_votes
            WHERE buyer_chat_id=$1 AND bot_id=$2 AND status=$3
            ORDER BY id DESC LIMIT 1""", int(buyer_chat_id), int(bot_id), DRAFT)
    return dict(row) if row else None


async def by_id(pool, vote_id: int) -> dict | None:
    row = await pool.fetchrow(
        "SELECT * FROM ask_friends_votes WHERE id=$1", int(vote_id))
    return dict(row) if row else None


async def by_poll(pool, poll_id: str) -> dict | None:
    row = await pool.fetchrow(
        "SELECT * FROM ask_friends_votes WHERE poll_id=$1", str(poll_id))
    return dict(row) if row else None


async def products_of(pool, vote: dict) -> list[dict]:
    """Товары подборки в порядке вариантов опроса."""
    from services import sales_showcase
    out = []
    for pid in [int(i) for i in (vote.get("product_ids") or [])]:
        p = await sales_showcase.product(pool, pid, int(vote["bot_id"]))
        if p:
            out.append(p)
    return out


async def post_to_chat(pool, http, token: str, vote: dict, chat_id: int) -> bool:
    """Отправить опрос в чат друзей. Один раз на подборку."""
    if str(vote.get("status")) != DRAFT:
        return False
    products = await products_of(pool, vote)
    bot_id = int(vote["bot_id"])
    payload = poll_payload(products, with_media=bot_id not in _NO_MEDIA)
    if not payload:
        return False
    res = await _send_poll(http, token, chat_id, payload, bot_id)
    if not res:
        return False
    poll = (res.get("poll") or {}) if isinstance(res, dict) else {}
    await pool.execute(
        """UPDATE ask_friends_votes
              SET chat_id=$2, message_id=$3, poll_id=$4, status=$5, updated_at=now()
            WHERE id=$1 AND status=$6""",
        int(vote["id"]), int(chat_id), int(res.get("message_id") or 0),
        str(poll.get("id") or "") or None, OPEN, DRAFT)
    return True


async def _send_poll(http, token: str, chat_id: int, payload: dict, bot_id: int):
    """sendPoll с медиа в вариантах, с откатом на опрос без картинок.

    `bot_api._call` ошибку Telegram не кидает, а возвращает конверт с ok=false,
    поэтому решение об откате принимается по ответу, а не по исключению.
    """
    from services import bot_api

    async def _try(options: list[dict]):
        try:
            return await bot_api._call(
                http, token, "sendPoll", chat_id=int(chat_id),
                question=payload["question"],
                options=json.dumps(options, ensure_ascii=False),
                is_anonymous=bool(payload.get("is_anonymous", True)))
        except Exception:
            log.warning("ask_friends: опрос не ушёл chat=%s", chat_id, exc_info=True)
            return None

    res = await _try(payload["options"])
    if isinstance(res, dict) and res.get("ok") and isinstance(res.get("result"), dict):
        return res["result"]
    if not any("media" in o for o in payload["options"]):
        return None
    # Медиа в вариантах этой версии Bot API не по зубам — больше не пробуем.
    _NO_MEDIA.add(int(bot_id))
    res = await _try([{"text": o["text"]} for o in payload["options"]])
    if isinstance(res, dict) and res.get("ok") and isinstance(res.get("result"), dict):
        return res["result"]
    log.warning("ask_friends: опрос без фото тоже не ушёл chat=%s", chat_id)
    return None


async def on_poll(pool, http, token: str, poll: dict) -> bool:
    """Обновление опроса от Telegram: считаем голоса, закрытый — разбираем."""
    vote = await by_poll(pool, str((poll or {}).get("id") or ""))
    if not vote:
        return False
    counts = [int((o or {}).get("voter_count") or 0) for o in (poll.get("options") or [])]
    await pool.execute(
        "UPDATE ask_friends_votes SET counts=$2::jsonb, updated_at=now() WHERE id=$1",
        int(vote["id"]), json.dumps(counts))
    if poll.get("is_closed"):
        await finish(pool, http, token, int(vote["id"]), counts=counts)
    return True


def _counts_of(vote: dict) -> list[int]:
    raw = vote.get("counts")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "[]")
        except ValueError:
            raw = []
    return [int(c or 0) for c in (raw or [])]


async def finish(pool, http, token: str, vote_id: int, *,
                 counts: list[int] | None = None) -> bool:
    """Закрыть голосование и разослать итог — покупателю и продавцу, один раз."""
    from services import bot_api
    row = await pool.fetchrow(
        """UPDATE ask_friends_votes SET status=$2, notified_at=now(), updated_at=now()
            WHERE id=$1 AND notified_at IS NULL RETURNING *""", int(vote_id), CLOSED)
    if not row:
        return False
    vote = dict(row)
    got = counts if counts is not None else _counts_of(vote)
    products = await products_of(pool, vote)
    if not products:
        return False
    won = winner_of([int(p["id"]) for p in products], got)
    if won:
        await pool.execute("UPDATE ask_friends_votes SET winner_product=$2 WHERE id=$1",
                           int(vote["id"]), int(won[0]))
    try:
        await bot_api.send_message(http, token, int(vote["buyer_chat_id"]),
                                   buyer_text(products, got))
    except Exception:
        log.debug("ask_friends: итог покупателю не ушёл", exc_info=True)
    owner = int(products[0].get("owner_id") or 0)
    if owner:
        try:
            await bot_api.send_message(http, token, owner, seller_text(products, got))
        except Exception:
            log.debug("ask_friends: итог продавцу не ушёл owner=%s", owner, exc_info=True)
    return True
