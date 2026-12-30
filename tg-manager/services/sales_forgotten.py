"""«Забытые деньги»: кто спрашивал о покупке и не получил ответа.

ЗАЧЕМ. Первая продажа в день регистрации уже лежит в переписке продавца: человек
спросил цену, а ответа не было. Искать новых покупателей для этого не нужно. Бот
находит такие вопросы, готовит каждому ответ с ценой из прайса и ссылкой на магазин,
а человек отправляет его одним нажатием.

ОТКУДА ПЕРЕПИСКА. Бот, подключённый через Telegram Business, видит только новое,
старого Telegram ему не отдаёт. Поэтому источники такие: подключённый аккаунт
(читаем сами), выгрузка result.json из Telegram Desktop и всё, что уже накопило
Хранилище.

ПРАВИЛА.
* Само ничего не уходит: каждое сообщение отправляет человек, по одному, и только
  тем, кто написал первым. Рассылки здесь нет.
* Чтение бережное: личные чаты без ответа за три месяца, не больше SCAN_CHATS.
* Без ИИ: вопрос о покупке узнаётся по словам, цена берётся из прайса.
* Вопросы клиентов лежат зашифрованными и удаляются через 30 дней.
"""
from __future__ import annotations

import asyncio
import html
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import quote

log = logging.getLogger(__name__)

CALLBACK_PREFIX = "fm:"
WAIT_AFTER = timedelta(hours=1)
WAIT_WITHIN = timedelta(days=90)
SCAN_DIALOGS = 400
SCAN_CHATS = 60
SENDS_PER_DAY = 40
KEEP_DAYS = 30

_ASK = re.compile(
    r"сколько\s+(?:сто|буд|за|выйдет|обойд)|поч[её]м|цен[аеуы]\b|стоимост|\bсто(?:ит|ят)\b|прайс|"
    r"\bкупить|\bкуплю|\bзака(?:жу|зать|зыва)|можно\s+заказ|\bвозьму\b|\bберу\b|в\s+наличии|"
    r"доставк\w*\s+(?:есть|сколько|куда)|(?:есть|сколько)\s+доставк|записаться|запишите|свободн\w+\s+(?:окн|врем|мест)|"
    r"\bhow much\b|\bprice\b", re.I)
# Курьер, банк и сам продавец в роли покупателя.
_NOT_ASK = re.compile(r"ваш\s+заказ|заказ\s+(?:доставлен|готов|отправлен|в пути)|куплю\s+(?:рекламу|канал|аккаунт)|"
                      r"предлага(?:ю|ем)|продвижени|код\s+подтвержд", re.I)


def is_ask(text: str) -> bool:
    """Вопрос о покупке. ЧИСТАЯ."""
    return bool(_ASK.search(text or "")) and not _NOT_ASK.search(text or "")


def find(chats: list[dict], now: datetime) -> list[dict]:
    """Чаты → кто спросил и ждёт. ЧИСТАЯ.

    chats — [{peer, name, messages: [{direction, at, text}]}] от старых к новым."""
    out = []
    for c in chats:
        msgs = c["messages"]
        last_out = max((i for i, m in enumerate(msgs) if m["direction"] == "out"), default=-1)
        tail = msgs[last_out + 1:]
        if not tail or not WAIT_AFTER < now - tail[-1]["at"] < WAIT_WITHIN:
            continue
        ask = next((m for m in reversed(tail) if is_ask(m["text"])), None)
        if ask:
            out.append({**{k: c.get(k) for k in ("peer", "name", "username", "access_hash")},
                        "ask": ask["text"][:500], "at": ask["at"]})
    return sorted(out, key=lambda x: x["at"], reverse=True)


# ── Ответ ────────────────────────────────────────────────────────────────────

def reply_text(name: str, ask: str, products: list[dict], shop_url: str) -> str:
    """Готовый ответ клиенту от имени продавца. ЧИСТАЯ."""
    from services import sales_guard
    from services.bot_sales_persona import format_price
    first = (name or "").split()[0] if (name or "").split() else ""
    hello = f"Здравствуйте, {first}!" if re.fullmatch(r"[^\W\d_]{2,20}", first) else "Здравствуйте!"
    hits = [p for p in sales_guard._mentioned(products, ask) if int(p.get("price_cents") or 0) > 0][:3] if products else []
    if hits:
        body = " ".join(f"«{p['name']}» — {format_price(int(p['price_cents']), p['currency'])}." for p in hits)
        end = f" Заказать можно здесь: {shop_url}" if shop_url else " Оформляем?"
    else:
        body = "Ваш вопрос ещё актуален?"
        end = f" Всё, что есть, с ценами: {shop_url}" if shop_url else " Отвечу сразу."
    return f"{hello} Простите за поздний ответ. {body}{end}"


def ago(at: datetime, now: datetime) -> str:
    """«3 дня назад». ЧИСТАЯ."""
    d = max(0, (now - at).days)
    if d == 0:
        return "сегодня"
    if d == 1:
        return "вчера"
    word = "дней" if 11 <= d % 100 <= 14 or d % 10 in (0, 5, 6, 7, 8, 9) else "день" if d % 10 == 1 else "дня"
    return f"{d} {word} назад"


def card(lead: dict, reply: str, left: int, now: datetime) -> tuple[str, list[list[dict]]]:
    """Карточка одного клиента: (текст, кнопки). ЧИСТАЯ."""
    text = (f"💸 <b>{html.escape(lead['name'] or 'Без имени')}</b> · {ago(lead['asked_at'], now)}\n"
            f"«{html.escape(lead['ask'][:300])}»\n\n<b>Готовый ответ:</b>\n{html.escape(reply)}\n\n"
            f"Ещё ждут ответа: {left}")
    i, rows = lead["id"], []
    if lead.get("account_id"):
        rows.append([{"text": "✅ Отправить от моего имени", "callback": f"{CALLBACK_PREFIX}s:{i}"}])
    if lead.get("username"):
        rows.append([{"text": "💬 Открыть чат с этим ответом", "url": f"https://t.me/{lead['username']}?text={quote(reply, safe='')}"}])
    elif not lead.get("account_id"):
        rows.append([{"text": "📋 Скопировать ответ", "copy": reply[:256]}])
    rows.append([{"text": "👌 Уже ответил", "callback": f"{CALLBACK_PREFIX}d:{i}"},
                 {"text": "🚫 Не клиент", "callback": f"{CALLBACK_PREFIX}x:{i}"}])
    rows.append([{"text": "Следующий ›", "callback": f"{CALLBACK_PREFIX}n:{i}"}])
    return text, rows


async def _goods(pool, owner_id: int) -> tuple[list[dict], str]:
    """Прайс владельца и ссылка на его магазин (если открыт)."""
    from services import bot_sales_persona as bsp
    from services import sales_shop
    products = []
    for p in await bsp.list_personas(pool, int(owner_id)):
        if p["is_active"] and p.get("disclose_prices", True):
            products += [{**x, "currency": bsp.catalog_currency(p)}
                         for x in await bsp.list_products(pool, p["id"], active_only=True)]
    shops = await sales_shop.of_owner(pool, int(owner_id))
    return products, sales_shop.link(shops[0]["token"]) if shops else ""


# ── База ─────────────────────────────────────────────────────────────────────

async def save(pool, owner_id: int, leads: list[dict], account_id: Optional[int] = None) -> int:
    """Запомнить найденных. Кому уже ответили или кого убрали, вернёт только новый вопрос."""
    from services.token_vault import encrypt_plaintext_token
    n = 0
    for x in leads:
        n += bool(await pool.fetchval(
            "INSERT INTO sales_forgotten(owner_id, peer_id, account_id, access_hash, username, name, ask_enc, asked_at) "
            "VALUES($1,$2,$3,$4,$5,$6,$7,$8) ON CONFLICT (owner_id, peer_id) DO UPDATE SET "
            "account_id=COALESCE(EXCLUDED.account_id, sales_forgotten.account_id), "
            "access_hash=COALESCE(EXCLUDED.access_hash, sales_forgotten.access_hash), "
            "username=COALESCE(NULLIF(EXCLUDED.username, ''), sales_forgotten.username), ask_enc=EXCLUDED.ask_enc, "
            "asked_at=EXCLUDED.asked_at, status='new', created_at=now() "
            "WHERE sales_forgotten.status='new' OR sales_forgotten.asked_at < EXCLUDED.asked_at RETURNING 1",
            int(owner_id), int(x["peer"]), account_id, x.get("access_hash"), (x.get("username") or "")[:64],
            (x.get("name") or "")[:120], encrypt_plaintext_token(x["ask"]), x["at"]))
    return n


async def scan_vault(pool, owner_id: int) -> int:
    """Хранилище и загруженная выгрузка: сколько человек ждут."""
    from services.token_vault import try_decrypt
    rows = await pool.fetch(
        "SELECT m.chat_id, m.peer_name, m.peer_username, m.msg_date, m.text_enc FROM vault_messages m "
        "WHERE m.owner_id=$1 AND m.direction='in' AND NOT m.is_deleted AND m.msg_date > now() - $2::interval "
        "AND NOT EXISTS (SELECT 1 FROM vault_messages o WHERE o.owner_id=$1 AND o.chat_id=m.chat_id "
        "AND o.direction='out' AND o.msg_date >= m.msg_date) ORDER BY m.msg_date DESC LIMIT 5000",
        int(owner_id), WAIT_WITHIN)
    chats: dict[int, dict] = {}
    for r in reversed(rows):
        c = chats.setdefault(int(r["chat_id"]), {"peer": int(r["chat_id"]), "messages": []})
        c["name"], c["username"] = r["peer_name"] or c.get("name"), r["peer_username"] or c.get("username")
        c["messages"].append({"direction": "in", "at": r["msg_date"], "text": try_decrypt(r["text_enc"] or "") or ""})
    leads = find([c for c in chats.values() if c["peer"] > 0], datetime.now(timezone.utc))
    return await save(pool, owner_id, leads)


async def _read(client, now: datetime) -> list[dict]:
    """Личные чаты аккаунта, где последнее слово за клиентом."""
    from services.dialog_walk import DialogWalk
    from services.telethon_guard import guarded_call
    chats: list[dict] = []
    walk = DialogWalk(client, where="sales_forgotten", limit=SCAN_DIALOGS)
    async for dg in walk:
        ent, last = dg.entity, getattr(dg, "message", None)
        if (not getattr(dg, "is_user", False) or getattr(ent, "bot", False) or getattr(ent, "is_self", False)
                or getattr(ent, "support", False) or last is None or getattr(last, "out", False)
                or not getattr(last, "date", None) or not WAIT_AFTER < now - last.date < WAIT_WITHIN):
            continue
        chats.append({"peer": int(dg.id), "name": dg.name or "", "username": getattr(ent, "username", None),
                      "access_hash": getattr(ent, "access_hash", None), "input": dg.input_entity})
        if len(chats) >= SCAN_CHATS:
            break
    walk.raise_if_nothing()
    for c in chats:
        got = await guarded_call(client, lambda c=c: asyncio.wait_for(client.get_messages(c["input"], limit=15), timeout=25),
                                 action="history")
        c["messages"] = [{"direction": "out" if m.out else "in", "at": m.date, "text": m.message or ""} for m in reversed(got)]
        await asyncio.sleep(0.3)
    return chats


async def scan_account(pool, owner_id: int, account_id: int) -> tuple[int, str]:
    """Прочитать чаты своего аккаунта. (сколько ждут, причина неудачи)."""
    from database import db
    from services import account_console as ac
    from services import lead_desk
    from services.account_manager import _make_client
    acc = await db.get_account_for_telethon(pool, int(account_id), int(owner_id))
    if not acc or not acc.get("session_str"):
        return 0, "Этот аккаунт сейчас недоступен."
    acc, now = dict(acc), datetime.now(timezone.utc)
    live, client, claimed = lead_desk._listener_client(int(account_id)), None, None
    try:
        if live is None:
            # Второе подключение той же сессии убило бы ключ: сначала захват.
            claimed, busy = await ac._claim(acc)
            if busy:
                return 0, ac._BUSY_RESULT["error"]
            client = _make_client(acc["session_str"], acc)
            await asyncio.wait_for(client.connect(), timeout=20)
        chats = await _read(live or client, now)
    except Exception as exc:
        log.warning("sales_forgotten: чаты аккаунта %s не прочитаны: %s", account_id, type(exc).__name__)
        return 0, (await ac.note_error(pool, acc, exc))[1]
    finally:
        if client is not None:
            try:
                await client.disconnect()
            except Exception:
                log.debug("sales_forgotten: отключение", exc_info=True)
        await ac._unclaim(claimed)
    return await save(pool, owner_id, find(chats, now), int(account_id)), ""


async def summary(pool, owner_id: int) -> str:
    """Итог поиска одной фразой."""
    from services import sales_guard
    from services.bot_sales_persona import format_price
    rows = await _waiting(pool, owner_id)
    if not rows:
        return "Все, кто спрашивал о покупке, получили ответ. Забытых нет."
    text = f"💸 <b>Спрашивали о покупке и не получили ответа: {len(rows)}</b>"
    products, _ = await _goods(pool, owner_id)
    hits = [p[0] for r in rows if products and (p := sales_guard._mentioned(products, r["ask"]))]
    currencies = {p["currency"] for p in hits}
    if len(currencies) == 1 and sum(int(p["price_cents"] or 0) for p in hits):
        text += f"\nТоваров из вашего прайса в этих вопросах на {format_price(sum(int(p['price_cents']) for p in hits), currencies.pop())}."
    return text + "\n\nПокажу каждого с готовым ответом. Без вашего нажатия ничего не уйдёт."


async def _waiting(pool, owner_id: int) -> list[dict]:
    from services.token_vault import try_decrypt
    rows = await pool.fetch("SELECT * FROM sales_forgotten WHERE owner_id=$1 AND status='new' "
                            "ORDER BY asked_at DESC, id LIMIT 500", int(owner_id))
    return [{**dict(r), "ask": try_decrypt(r["ask_enc"]) or ""} for r in rows]


async def pending(pool, owner_id: int) -> list[dict]:
    """Ждущие ответа, каждый с готовым текстом — для ЛЮБОГО интерфейса.

    Боту хватало `show`: одна карточка за раз, текстом и кнопками. Мини-аппу
    (docs/INTENT.md, замысел 3) нужен список: кто спрашивал, о чём, когда и
    что уйдёт, если владелец нажмёт. Иначе каждая сторона собирала бы ответ
    своим кодом, и «в боте одно, в приложении другое» вернулось бы на первой
    правке прайса.

    Сам вопрос клиента лежит зашифрованным (`ask_enc`) и наружу отдаётся
    только владельцу этих строк: выборка `_waiting` уже по `owner_id`.
    """
    rows = await _waiting(pool, owner_id)
    if not rows:
        return []
    products, url = await _goods(pool, owner_id)
    now = datetime.now(timezone.utc)
    out = []
    for r in rows:
        out.append({
            "id": int(r["id"]),
            "name": r["name"] or "",
            "ask": r["ask"],
            "asked_at": r["asked_at"].isoformat() if r.get("asked_at") else None,
            "ago": ago(r["asked_at"], now) if r.get("asked_at") else "",
            "account_id": r.get("account_id"),
            "reply": reply_text(r["name"] or "", r["ask"], products, url),
        })
    return out


async def show(pool, owner_id: int, after: int = 0) -> Optional[tuple[str, list[list[dict]]]]:
    """Следующая карточка после `after` (по кругу). None — никого не осталось."""
    rows = await _waiting(pool, owner_id)
    if not rows:
        return None
    ids = [r["id"] for r in rows]
    lead = rows[(ids.index(after) + 1) % len(rows)] if after in ids else rows[0]
    products, url = await _goods(pool, owner_id)
    return card(lead, reply_text(lead["name"], lead["ask"], products, url), len(rows) - 1, datetime.now(timezone.utc))


async def mark(pool, owner_id: int, lead_id: int, status: str) -> bool:
    return bool(await pool.fetchval(
        "UPDATE sales_forgotten SET status=$3, acted_at=now() WHERE id=$1 AND owner_id=$2 AND status='new' RETURNING 1",
        int(lead_id), int(owner_id), status))


async def send(pool, owner_id: int, lead_id: int) -> str:
    """Отправить готовый ответ с аккаунта продавца. Пусто — ушло, иначе причина."""
    from database import db
    from services import account_console, lead_desk
    lead = next((x for x in await _waiting(pool, owner_id) if x["id"] == int(lead_id)), None)
    if not lead or not lead["account_id"]:
        return "Этому клиенту уже ответили."
    if int(await pool.fetchval("SELECT COUNT(*) FROM sales_forgotten WHERE account_id=$1 AND status='sent' "
                               "AND acted_at > now() - INTERVAL '1 day'", lead["account_id"]) or 0) >= SENDS_PER_DAY:
        return f"За сутки с этого аккаунта ушло {SENDS_PER_DAY} ответов. Остальным лучше ответить завтра: так Telegram не примет это за рассылку."
    acc = await db.get_account_for_telethon(pool, lead["account_id"], int(owner_id))
    if not acc or not acc.get("session_str"):
        return "Аккаунт сейчас недоступен."
    if not await mark(pool, owner_id, lead_id, "sending"):      # второе нажатие второго сообщения не отправит
        return "Этому клиенту уже ответили."
    products, url = await _goods(pool, owner_id)
    text, why, back = reply_text(lead["name"], lead["ask"], products, url), "", "new"
    try:
        live = lead_desk._listener_client(int(lead["account_id"]))
        if live is not None:
            peer = await account_console._warm_entity(live, int(lead["peer_id"]), lead["access_hash"])
            await asyncio.wait_for(live.send_message(peer, text), timeout=25)
        else:
            res = await account_console.send_text(acc["session_str"], dict(acc), int(lead["peer_id"]), text,
                                                  lead["access_hash"], pool)
            why = "" if res.get("ok") else str(res.get("error") or "Telegram не принял сообщение.")
            if res.get("code") == "network":
                # Обрыв мог случиться уже после отправки: второй раз то же самое не шлём.
                why, back = f"{why} Проверьте в чате, ушло ли сообщение.", "skipped"
    except asyncio.TimeoutError:
        # Могло и уйти: второй раз то же самое человеку не шлём.
        why, back = "Telegram не ответил вовремя. Проверьте в чате, ушло ли сообщение.", "skipped"
    except Exception as exc:
        why = (await account_console.note_error(pool, dict(acc), exc))[1]
    await pool.execute("UPDATE sales_forgotten SET status=$2, acted_at=now() WHERE id=$1", int(lead_id), back if why else "sent")
    return why


async def accounts(pool, owner_id: int) -> list[dict]:
    """Живые аккаунты, чью переписку можно прочитать."""
    from services import account_sales
    return [a for a in await account_sales.accounts_for_owner(pool, int(owner_id))][:8]


async def cleanup(pool) -> None:
    await pool.execute("DELETE FROM sales_forgotten WHERE created_at < now() - make_interval(days => $1)", KEEP_DAYS)
