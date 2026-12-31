"""Единый инбокс: ответы людей со всех аккаунтов, Хранилища и ботов-продавцов.

Зачем. Человек, получивший рассылку, отвечает тому аккаунту, который ему
написал. Аккаунтов у владельца десятки, и ответ видно только в самом Telegram,
открыв нужную сессию. Ответы же бизнес-аккаунта лежат в Хранилище
(vault_messages), а переписка ботов-продавцов — в bot_sales_dialogs. Три
разных места, и ни в одном нельзя увидеть «кто сейчас ждёт ответа».

Плюс операторский релей ботов (relay_sessions/relay_messages): переписка,
которую бот пересылает оператору. Здесь все четыре сводятся в один список РАЗГОВОРОВ по человеку (peer_user_id):
один человек, написавший двум аккаунтам и боту, — это одна строка, а не три.
Каналы, через которые он писал, перечисляются в строке.

Чистые функции (`merge_threads`, `merge_messages`) отделены от выборки из базы:
их проверяют тесты без пула, а запросы — тест против настоящей схемы.

Входящий текст из Telegram — данные, не инструкции: здесь он только хранится
(зашифрованным) и показывается, никуда не исполняется.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

log = logging.getLogger(__name__)

SRC_FLEET = "fleet"     # аккаунт флота (inbox_messages)
SRC_VAULT = "vault"     # бизнес-аккаунт (vault_messages)
SRC_BOT = "bot"         # бот-продавец (bot_sales_dialogs)
SRC_RELAY = "relay"     # операторский релей бота (relay_sessions/relay_messages)

SOURCE_LABEL = {
    SRC_FLEET: "Аккаунт",
    SRC_VAULT: "Хранилище",
    SRC_BOT: "Бот-продавец",
    SRC_RELAY: "Релей бота",
}

_PREVIEW = 140


def _ts(v):
    """Время для сортировки: naive считаем UTC, None — самое раннее."""
    if v is None:
        return datetime.min.replace(tzinfo=timezone.utc)
    if isinstance(v, datetime) and v.tzinfo is None:
        return v.replace(tzinfo=timezone.utc)
    return v


def _decrypt(enc):
    if not enc:
        return ""
    try:
        from services.token_vault import decrypt_token
        return decrypt_token(enc) or ""
    except Exception:
        return ""


# ── Запись ─────────────────────────────────────────────────────────────────

async def record_incoming(pool, owner_id: int, account_id: int, peer: dict,
                          msg_id: int, text: str, msg_date=None) -> bool:
    """Сохранить входящее личное сообщение аккаунта флота. True — записано.

    Идемпотентно по (account_id, peer_user_id, msg_id): повторная доставка
    апдейта Telegram (а она бывает после переподключения) дубля не даёт.
    """
    pid = peer.get("peer_user_id")
    if not all(type(value) is int and 0 < value < 2**63 for value in (owner_id, account_id, pid, msg_id)):
        return False
    from services.token_vault import encrypt_plaintext_token
    text_enc = encrypt_plaintext_token(text) if text else None
    status = await pool.execute(
        """INSERT INTO inbox_messages
               (owner_id, account_id, peer_user_id, peer_name, peer_username,
                msg_id, text_enc, msg_date)
           SELECT a.owner_id, a.id, $3, $4, $5, $6, $7, COALESCE($8, now())
             FROM tg_accounts a
            WHERE a.owner_id=$1 AND a.id=$2
              AND a.is_active IS TRUE AND a.listener_enabled IS TRUE
              AND COALESCE(a.acc_status, 'active')='active'
           FOR SHARE OF a
           ON CONFLICT (account_id, peer_user_id, msg_id) DO NOTHING""",
        int(owner_id), int(account_id), int(pid), peer.get("peer_name"),
        peer.get("peer_username"), int(msg_id), text_enc, msg_date)
    return str(status).endswith(" 1")


async def record_incoming_with_alert(pool, owner_id: int, account_id: int, peer: dict,
                                     msg_id: int, text: str, msg_date=None) -> bool:
    """Persist an inbox record and, if opted in, its owner-only notification.

    Alert storage is a savepoint: failure cannot discard the conversation.
    Provider/webhook replays never duplicate the initial successful enqueue.
    """
    from services import crm_inbound_outbox

    async with pool.acquire() as conn, conn.transaction():
        inserted = await record_incoming(conn, owner_id, account_id, peer, msg_id, text, msg_date)
        if not inserted:
            return False
        if msg_date is not None:
            now = datetime.now(timezone.utc)
            # Reconnect can deliver historical updates through the live
            # handler. Keep the inbox record, but don't notify on catch-up.
            if not (isinstance(msg_date, datetime) and msg_date.utcoffset() is not None
                    and now - timedelta(minutes=10) <= msg_date <= now + timedelta(minutes=1)):
                return True
        try:
            async with conn.transaction():
                await crm_inbound_outbox.enqueue(conn, owner_id=owner_id, account_id=account_id,
                                                 peer_user_id=peer["peer_user_id"], msg_id=msg_id)
        except Exception as exc:
            log.warning("CRM inbound alert enqueue unavailable (%s)", type(exc).__name__)
        return True


async def mark_read(pool, owner_id: int, peer_user_id: int) -> int:
    """Отметить прочитанными все входящие от человека. Возвращает сколько."""
    status = await pool.execute(
        "UPDATE inbox_messages SET is_read=TRUE "
        "WHERE owner_id=$1 AND peer_user_id=$2 AND NOT is_read",
        int(owner_id), int(peer_user_id))
    try:
        return int(str(status).split()[-1])
    except (ValueError, IndexError):
        return 0


# ── Чистое слияние ─────────────────────────────────────────────────────────

def merge_threads(fleet=None, vault=None, bots=None, contacts=None,
                  only_waiting: bool = False, limit: int = 100,
                  relay=None) -> list[dict]:
    """Свести разговоры трёх источников в один список по человеку.

    fleet: [{peer_user_id, peer_name, peer_username, account_id, last_at,
             last_text, unread, total}] — по одной строке на (человек, аккаунт);
    vault: [{peer_user_id, peer_name, peer_username, last_at, last_text,
             last_direction, total}];
    bots:  [{peer_user_id, peer_name, peer_username, bot_id, bot_username,
             last_at, last_text, last_role, handed_off, total}];
    relay: [{peer_user_id, peer_name, peer_username, bot_id, bot_username,
             session_id, last_at, last_text, last_direction, total}];
    contacts: {peer_user_id: contact_id}.

    «Ждёт ответа» — последнее слово в разговоре за человеком: входящее на
    аккаунт флота (исходящих аккаунта мы не видим, поэтому непрочитанное
    входящее и есть ожидание), входящее в Хранилище, реплика покупателя боту
    или передача бота человеку (handoff).
    """
    contacts = contacts or {}
    by: dict[int, dict] = {}

    def _slot(pid, name, username):
        t = by.get(pid)
        if t is None:
            t = {"peer_user_id": pid, "name": name or "", "username": username or "",
                 "last_at": None, "last_text": "", "last_source": None,
                 "channels": [], "unread": 0, "total": 0, "waiting": False,
                 "contact_id": contacts.get(pid)}
            by[pid] = t
        if not t["name"] and name:
            t["name"] = name
        if not t["username"] and username:
            t["username"] = username
        return t

    def _touch(t, at, text, src, waiting, enc=None):
        if t["last_at"] is None or _ts(at) >= _ts(t["last_at"]):
            t["last_at"] = at
            t["last_text"] = (text or "")[:_PREVIEW]
            t["last_source"] = src
            t["waiting"] = bool(waiting)
            # Зашифрованный текст расшифровывает вызывающий — и только у тех
            # разговоров, что попадут на экран (см. list_threads).
            if enc is not None or "last_text_enc" in t:
                t["last_text_enc"] = enc

    for r in fleet or []:
        pid = r.get("peer_user_id")
        if not pid:
            continue
        t = _slot(pid, r.get("peer_name"), r.get("peer_username"))
        unread = int(r.get("unread") or 0)
        t["unread"] += unread
        t["total"] += int(r.get("total") or 0)
        t["channels"].append({"source": SRC_FLEET, "account_id": r.get("account_id"),
                              "label": f"Аккаунт #{r.get('account_id')}"})
        _touch(t, r.get("last_at"), r.get("last_text"), SRC_FLEET, unread > 0,
               r.get("last_text_enc"))

    for r in vault or []:
        pid = r.get("peer_user_id")
        if not pid:
            continue
        t = _slot(pid, r.get("peer_name"), r.get("peer_username"))
        t["total"] += int(r.get("total") or 0)
        t["channels"].append({"source": SRC_VAULT, "label": "Хранилище"})
        _touch(t, r.get("last_at"), r.get("last_text"), SRC_VAULT,
               r.get("last_direction") == "in", r.get("last_text_enc"))

    for r in bots or []:
        pid = r.get("peer_user_id")
        if not pid:
            continue
        t = _slot(pid, r.get("peer_name"), r.get("peer_username"))
        t["total"] += int(r.get("total") or 0)
        bu = r.get("bot_username")
        t["channels"].append({"source": SRC_BOT, "bot_id": r.get("bot_id"),
                              "label": f"Бот @{bu}" if bu else "Бот-продавец"})
        _touch(t, r.get("last_at"), r.get("last_text"), SRC_BOT,
               bool(r.get("handed_off")) or r.get("last_role") == "user")

    for r in relay or []:
        pid = r.get("peer_user_id")
        if not pid:
            continue
        t = _slot(pid, r.get("peer_name"), r.get("peer_username"))
        t["total"] += int(r.get("total") or 0)
        bu = r.get("bot_username")
        t["channels"].append({"source": SRC_RELAY, "bot_id": r.get("bot_id"),
                              "session_id": r.get("session_id"),
                              "label": f"Релей @{bu}" if bu else "Релей бота"})
        _touch(t, r.get("last_at"), r.get("last_text"), SRC_RELAY,
               r.get("last_direction") == "in")

    out = list(by.values())
    # Ждущие ответа — первыми, внутри — самые свежие сверху.
    out.sort(key=lambda t: (not t["waiting"], -_ts(t["last_at"]).timestamp()))
    if only_waiting:
        out = by_longest_wait([t for t in out if t["waiting"]])
    return out[: max(1, int(limit))]


def by_longest_wait(threads: list[dict]) -> list[dict]:
    """Ждущие — тот, кто ждёт ДОЛЬШЕ всех, сверху. ЧИСТАЯ.

    Общий список сортируется «самые свежие сверху», и под вкладкой «Ждут
    ответа» это переворачивало смысл: написавший минуту назад оказывался
    первым, а забытый со вчера — в самом низу, куда никто не доскроллит.
    Теряют как раз тех, кто внизу.
    """
    return sorted(threads, key=lambda t: _ts(t["last_at"]).timestamp())


def merge_messages(fleet=None, vault=None, bots=None, limit: int = 200,
                   relay=None) -> list[dict]:
    """Одна лента сообщений разговора из всех источников, по времени (старые сверху).

    Каждый элемент: {at, direction: in|out, text, source, channel}; у сообщений
    флота ещё account_id — аккаунт, на который написал человек.
    """
    items: list[dict] = []
    for r in fleet or []:
        items.append({"at": r.get("msg_date"), "direction": "in",
                      "text": r.get("text") or "", "source": SRC_FLEET,
                      "channel": f"Аккаунт #{r.get('account_id')}",
                      # Каким аккаунтом флота пришло — по нему черновик ответа
                      # берёт голос персоны этого аккаунта.
                      "account_id": r.get("account_id")})
    for r in vault or []:
        items.append({"at": r.get("msg_date"), "direction": r.get("direction") or "in",
                      "text": r.get("text") or "", "source": SRC_VAULT,
                      "channel": "Хранилище",
                      # Стикер или фото без подписи: текста нет, но реплика
                      # была — сводка по клиенту не должна её терять.
                      "media": r.get("media_type")})
    for r in bots or []:
        bu = r.get("bot_username")
        for turn in r.get("history") or []:
            role = turn.get("role")
            if role not in ("user", "assistant"):
                continue
            items.append({"at": turn.get("at") or r.get("last_at"),
                          "direction": "in" if role == "user" else "out",
                          "text": str(turn.get("content") or ""), "source": SRC_BOT,
                          "channel": f"Бот @{bu}" if bu else "Бот-продавец",
                          "bot_id": r.get("bot_id")})
    for r in relay or []:
        bu = r.get("bot_username")
        items.append({"at": r.get("created_at"), "direction": r.get("direction") or "in",
                      "text": r.get("text") or "", "source": SRC_RELAY,
                      "channel": f"Релей @{bu}" if bu else "Релей бота",
                      "bot_id": r.get("bot_id")})
    # Сортировка устойчивая: реплики бота без своего времени остаются в
    # исходном порядке диалога.
    items.sort(key=lambda m: _ts(m["at"]))
    return items[-max(1, int(limit)):]


# ── Выборка из базы ────────────────────────────────────────────────────────

async def _safe(pool, q, *a):
    """Источник, которого нет (таблица не создана), не роняет весь инбокс."""
    try:
        return [dict(r) for r in (await pool.fetch(q, *a) or [])]
    except Exception:
        log.debug("unified_inbox: источник недоступен: %s", q[:60], exc_info=True)
        return []


OVERDAY_HOURS = 24      # столько ждут те, кого обычно теряют


def overday_only(threads: list[dict], now=None) -> list[dict]:
    """Только те, кто ждёт дольше суток. ЧИСТАЯ.

    Отбор точный, по всем разговорам владельца, а не по загруженной
    странице: иначе «семеро горят» означало бы «семеро среди первой сотни».
    """
    now = now or datetime.now(timezone.utc)
    edge = now - timedelta(hours=OVERDAY_HOURS)
    return [t for t in threads if _ts(t["last_at"]) <= edge]


def _as_dt(v):
    """Время реплики как datetime, чем бы оно ни пришло. None — непонятное."""
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=timezone.utc)
    if isinstance(v, str) and v.strip():
        try:
            at = datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return at if at.tzinfo else at.replace(tzinfo=timezone.utc)
    return None


def waiting_for(messages: list[dict], now=None) -> dict | None:
    """Сколько человек ждёт ответа прямо сейчас. ЧИСТАЯ.

    None — ждать нечего: сообщений нет или последним писали МЫ. Иначе
    {hours, minutes, overday, since}: сколько прошло с его последней реплики.

    Считается по последней реплике ленты, а не по первой непрочитанной: если
    человек написал трижды, ждёт он с первого сообщения, но отвечать ему всё
    равно на последнее, и «ждёт 3 часа» про свежую реплику честнее, чем про
    начало серии.
    """
    last_at = None
    last = None
    for m in messages or []:
        # Время реплики бота-продавца приходит строкой из JSON истории, а
        # аккаунта — настоящим datetime: считать разницу можно только после
        # приведения, иначе ручка переписки падает целиком (27.12.2026).
        at = _as_dt(m.get("at"))
        if at is None:
            continue
        if last_at is None or at >= last_at:
            last_at, last = at, m
    if last is None or (last.get("direction") or "in") != "in":
        return None
    at = last_at
    gap = (now or datetime.now(timezone.utc)) - at
    secs = max(0, int(gap.total_seconds()))
    return {
        "hours": secs // 3600,
        "minutes": (secs % 3600) // 60,
        "overday": secs >= OVERDAY_HOURS * 3600,
        "since": _iso_v(last["at"]),
    }


QUERY_MAX = 64   # длиннее никто не ищет: это уже не поиск, а вставка текста


def search_threads(threads: list[dict], query: str, decrypt=None) -> list[dict]:
    """Разговоры, где встречается запрос: имя, ник, id или текст последнего.

    ЧИСТАЯ (расшифровка приходит аргументом). Экран искал по ЗАГРУЖЕННОЙ
    сотне и писал «Ничего не найдено»: у владельца с тридцатью тысячами
    разговоров это читалось как «такого человека нет». Слияние и так идёт по
    всем разговорам владельца, поэтому отбор здесь честный.

    Текст последнего сообщения лежит шифром, и расшифровывается он только
    ради поиска: без этого «найти по слову из переписки» было бы обещанием,
    которого продукт не держит.
    """
    # «Пётр» и «Петр» для ищущего — одно слово: без этого поиск по имени с
    # «ё» не находил бы человека, который есть.
    def fold(value: str) -> str:
        return str(value or "").lower().replace("ё", "е")

    needle = fold(str(query or "").strip().lstrip("@"))[:QUERY_MAX]
    if not needle:
        return list(threads)
    out = []
    for t in threads:
        hay = [str(t.get("name") or ""), str(t.get("username") or ""),
               str(t.get("peer_user_id") or ""), str(t.get("last_text") or "")]
        enc = t.get("last_text_enc")
        if enc and decrypt is not None:
            try:
                hay.append(str(decrypt(enc) or ""))
            except Exception:  # noqa: BLE001 — сломанный шифр не ломает поиск
                log.warning("поиск входящих: текст не расшифрован", exc_info=True)
        if needle in fold(" ".join(hay)):
            out.append(t)
    return out


def filter_by_intent(threads: list[dict], intent: str, decrypt=None,
                     classify=None) -> list[dict]:
    """Ждущие разговоры с таким типом входящего. ЧИСТАЯ (разбор — аргументом).

    Метки «Готов купить», «Спрашивает цену», «Жалоба», «Вопрос» уже стояли на
    строках списка, но отобрать по ним было нечем: владелец с сотней ждущих
    читал их глазами. «Покажи тех, кто готов купить» — это первый вопрос утра,
    и ответ на него не должен зависеть от того, сколько строк влезло.

    Отбор только по ЖДУЩИМ: у отвеченного разговора тип входящего ничего не
    значит — человек уже не ждёт, и показывать его под «Готов купить» значило
    бы звать владельца к делу, которого нет.
    """
    if not intent or classify is None:
        return list(threads)
    out = []
    for t in threads:
        if not t.get("waiting"):
            continue
        text = str(t.get("last_text") or "")
        enc = t.get("last_text_enc")
        if not text and enc and decrypt is not None:
            try:
                text = str(decrypt(enc) or "")
            except Exception:  # noqa: BLE001 — сломанный шифр не ломает отбор
                log.warning("отбор входящих по типу: текст не расшифрован", exc_info=True)
                text = ""
        if classify(text) == intent:
            out.append(t)
    return out


def without_card(threads: list[dict]) -> list[dict]:
    """Разговоры, у которых нет карточки клиента в CRM. ЧИСТАЯ.

    Новые покупатели приходят потоком, и в списке они ничем не отличались от
    давних клиентов: чтобы найти тех, кого ещё не завели, оператор открывал
    разговоры подряд. Карточка решает всё остальное — воронка, обещания,
    напоминания ключуются по ней, — поэтому «кого ещё нет в CRM» это отбор, а
    не разглядывание списка.
    """
    return [t for t in threads if not t.get("contact_id")]


async def list_threads(pool, owner_id: int, *, only_waiting: bool = False,
                       limit: int = 100, offset: int = 0,
                       only_overday: bool = False,
                       source: str | None = None,
                       query: str | None = None,
                       intent: str | None = None,
                       unknown: bool = False,
                       snoozed_only: bool = False) -> dict:
    """Разговоры владельца из всех источников + счётчики для шапки."""
    uid = int(owner_id)
    fleet_q = _safe(pool,
        """SELECT DISTINCT ON (peer_user_id, account_id)
                  peer_user_id, account_id, peer_name, peer_username,
                  msg_date AS last_at, text_enc,
                  COUNT(*) FILTER (WHERE NOT is_read)
                      OVER (PARTITION BY peer_user_id, account_id) AS unread,
                  COUNT(*) OVER (PARTITION BY peer_user_id, account_id) AS total
             FROM inbox_messages
            WHERE owner_id=$1
            ORDER BY peer_user_id, account_id, msg_date DESC""", uid)
    # Текст НЕ расшифровываем здесь: строк столько, сколько разговоров у
    # владельца (десятки тысяч), а на экран уходит сотня. Расшифровка стоит
    # десятки микросекунд на строку, и на 30 000 разговоров Хранилища экран
    # «Входящие» открывался ~5 с только из-за неё. Шифр едет через слияние и
    # раскрывается у тех, кого покажем.
    vault_q = _safe(pool,
        """SELECT DISTINCT ON (chat_id)
                  chat_id AS peer_user_id, peer_name, peer_username,
                  COALESCE(msg_date, created_at) AS last_at, text_enc,
                  direction AS last_direction,
                  COUNT(*) OVER (PARTITION BY chat_id) AS total
             FROM vault_messages
            WHERE owner_id=$1 AND chat_id > 0 AND NOT is_deleted
            ORDER BY chat_id, COALESCE(msg_date, created_at) DESC""", uid)
    bots_q = _safe(pool,
        """SELECT d.customer_chat_id AS peer_user_id, d.bot_id, b.username AS bot_username,
                  d.last_at, d.history, d.handed_off, d.msg_count AS total,
                  bu.first_name AS peer_name, bu.username AS peer_username
             FROM bot_sales_dialogs d
             LEFT JOIN managed_bots b ON b.bot_id = d.bot_id
             LEFT JOIN bot_users bu ON bu.bot_id = d.bot_id AND bu.user_id = d.customer_chat_id
            WHERE d.owner_id=$1
            ORDER BY d.last_at DESC LIMIT 500""", uid)
    relay_q = _safe(pool,
        """SELECT DISTINCT ON (s.id)
                  s.id AS session_id, s.user_id AS peer_user_id, s.bot_id,
                  b.username AS bot_username, s.first_name AS peer_name,
                  s.username AS peer_username, s.messages_count AS total,
                  m.created_at AS last_at, m.text AS last_text,
                  m.direction AS last_direction
             FROM relay_sessions s
             JOIN managed_bots b ON b.bot_id = s.bot_id
             JOIN relay_messages m ON m.session_id = s.id
            WHERE b.added_by=$1
            ORDER BY s.id, m.created_at DESC""", uid)
    # Четыре источника независимы — одним кругом до базы (база в другом
    # регионе: по очереди они стоили ~0,6 с, прод 17.12.2026).
    fleet, vault, bots, relay = await asyncio.gather(fleet_q, vault_q, bots_q, relay_q)
    for r in fleet:
        r["last_text_enc"] = r.pop("text_enc", None)
    for r in vault:
        r["last_text_enc"] = r.pop("text_enc", None)
    for r in bots:
        hist = _as_list(r.pop("history", None))
        last = hist[-1] if hist else {}
        r["last_text"] = str(last.get("content") or "")
        r["last_role"] = last.get("role")
    pids = sorted({r["peer_user_id"] for r in fleet + vault + bots + relay
                   if r.get("peer_user_id")})
    contacts = {}
    if pids:
        rows = await _safe(pool,
            "SELECT telegram_user_id, id FROM unified_contacts "
            "WHERE owner_id=$1 AND telegram_user_id = ANY($2::bigint[])", uid, pids)
        contacts = {r["telegram_user_id"]: str(r["id"]) for r in rows}
    # Слияние — чистый Python по всем разговорам владельца (на 30 000 — около
    # 0,3 с). В потоке, чтобы не останавливать цикл событий процесса: в нём
    # же живут бот и исполнитель операций.
    all_threads = await asyncio.to_thread(
        merge_threads, fleet, vault, bots, contacts, limit=100_000, relay=relay)
    # Цена страницы: слияние идёт по ВСЕМ разговорам владельца на каждый
    # запрос, поэтому догрузка стоит столько же, сколько первая страница
    # (~0,3 с на 30 000). Это сознательный размен: без смещения часть
    # переписки была недостижима вовсе. Если догрузка станет частой, следующий
    # шаг — курсор по (last_at, peer_user_id), а не ещё один проход.
    # Страница, а не первая сотня навсегда. Экран писал «Все · 30 000» и
    # показывал сто разговоров: до сто первого нельзя было добраться никаким
    # действием, а поиск по экрану шёл по тем же ста. Слияние всё равно идёт
    # по всем разговорам владельца, поэтому смещение здесь — просто срез.
    picked = (by_longest_wait([t for t in all_threads if t["waiting"]]) if only_waiting
              else all_threads)
    # Отложенные («вернусь к этому позже»): до срока они уходят из «ждут
    # ответа» и не считаются горящими, но НЕ исчезают — срок пройдёт, и
    # разговор вернётся сам. Вне вкладки ждущих список полный: решение
    # временное, и прятать человека совсем нельзя.
    from services import inbox_snooze as _snz
    snoozed = await _snz.active(pool, uid)
    if snoozed_only:
        # Срез «отложенные»: без него отложенный разговор находился только
        # пролистыванием всего ящика, то есть «отложил» значило «потерял».
        picked = _snz.only_snoozed(picked, snoozed)
    elif only_waiting and snoozed:
        picked = _snz.hide_snoozed(picked, snoozed)
    # «Дольше суток» — срез внутри ждущих: у отвеченного разговора срок
    # ожидания не считается вовсе, поэтому вне вкладки ждущих отбора нет.
    if only_overday and only_waiting:
        picked = overday_only(picked)
    # Срез по источнику: «покажи тех, кто пишет ботам-продавцам». Источники
    # уже лежат в разговоре (`channels`), а экран показывал их только
    # подписью — отобрать по ним было нечем. Слияние всё равно идёт по всем
    # разговорам, поэтому отбор здесь честный, а не по загруженной странице.
    src = str(source or "").strip().lower()
    if src in SOURCE_LABEL:
        picked = [t for t in picked
                  if any(c.get("source") == src for c in (t.get("channels") or []))]
    else:
        src = ""
    # Поиск — тоже отбор, и он идёт по ВСЕМ разговорам владельца, а не по
    # загруженной сотне. Расшифровка текста стоит десятки микросекунд на
    # строку, поэтому она в потоке и только когда поиск вправду просили.
    needle = str(query or "").strip()[:QUERY_MAX]
    if needle:
        picked = await asyncio.to_thread(search_threads, picked, needle, _decrypt)
    # Тип входящего — тоже отбор, и считает его сервер по всем ждущим
    # разговорам владельца. Разбор фразами мгновенный, но текст лежит шифром,
    # поэтому расшифровка идёт в потоке и только когда отбор просили.
    from services.ai_inbox_assist import INTENTS, classify_text
    want = str(intent or "").strip()
    if want in INTENTS and want != "other":
        picked = await asyncio.to_thread(
            filter_by_intent, picked, want, _decrypt, classify_text)
    else:
        want = ""
    # «Без карточки» — отбор по всем разговорам владельца, а не по странице:
    # иначе «новых восемь» значило бы «восемь среди загруженной сотни».
    no_card = bool(unknown)
    if no_card:
        picked = without_card(picked)
    by_source = {key: 0 for key in SOURCE_LABEL}
    for t in ([x for x in all_threads if x["waiting"]] if only_waiting else all_threads):
        for key in {c.get("source") for c in (t.get("channels") or [])}:
            if key in by_source:
                by_source[key] += 1
    off = max(0, int(offset or 0))
    threads = picked[off: off + max(1, int(limit))]
    # Ночь ли сейчас у собеседника — только по СТРАНИЦЕ: разговоров у
    # владельца десятки тысяч, а на экран уходит сотня, и пояс каждого
    # считается по его собственным часам (services/peer_night.py).
    try:
        from services import peer_night as _pn
        night = await _pn.night_for(pool, uid, [t["peer_user_id"] for t in threads])
    except Exception:
        log.warning("unified_inbox: ночь собеседников не посчитана", exc_info=True)
        night = {}
    for t in threads:
        # Отложенный разговор говорит об этом сам — и на вкладке «все», где он
        # остаётся виден: иначе владелец решил бы, что человек забыт.
        snz = snoozed.get(t["peer_user_id"])
        if snz:
            t["snoozed_until"] = snz["until_at"]
            t["snoozed_words"] = _snz.until_words(snz["until_at"])
            if snz["note"]:
                t["snoozed_note"] = snz["note"]
        # Ключа нет вовсе, когда время человека ещё не набрали: экран тогда
        # не говорит о нём ничего, а не выдаёт «у него день» за знание.
        if t["peer_user_id"] in night:
            t["night"] = bool(night[t["peer_user_id"]])
        if "last_text_enc" in t:
            enc = t.pop("last_text_enc")
            if enc:
                t["last_text"] = _decrypt(enc)[:_PREVIEW]
    _waiting_all = [t for t in all_threads if t["waiting"]]
    _waiting_live = _snz.hide_snoozed(_waiting_all, snoozed) if snoozed else _waiting_all
    return {
        "threads": [_iso(t) for t in threads],
        "total": len(all_threads),
        # Итог ТЕКУЩЕГО среза: под вкладкой «Ждут ответа» строка «показано 100
        # из 30 000» звала бы догружать отвеченные.
        "shown_total": len(picked),
        "source": src,
        # Экран должен знать, что искал СЕРВЕР: иначе он снова начал бы
        # уверять, что ищет по всему ящику, отбирая загруженное.
        "query": needle,
        "intent": want,
        "unknown": no_card,
        # Экран должен знать, что сервер отбирал именно отложенных: иначе
        # чип остался бы нажатым над полным ящиком.
        "snoozed_only": bool(snoozed_only),
        # Сколько разговоров ещё не стали клиентами — точное число по всему
        # ящику: чип без числа не зовёт нажать, а число по странице врёт.
        "no_card": len(without_card([x for x in all_threads if x["waiting"]]
                                    if only_waiting else all_threads)),
        "by_source": by_source,
        "source_labels": dict(SOURCE_LABEL),
        "offset": off,
        "has_more": off + len(threads) < len(picked),
        # Ждущие и горящие — БЕЗ отложенных: значок не должен звать туда, куда
        # владелец сам решил вернуться позже. Сколько именно отложено, экран
        # говорит отдельной строкой, так что число не теряется.
        "waiting": len(_waiting_live),
        # Отложенных считаем разницей, а не наличием строки: срок мог пройти, и
        # такой разговор снова ждёт ответа, а не отложен.
        "snoozed": len(_waiting_all) - len(_waiting_live),
        # Точное число горящих: считаем по ВСЕМ разговорам, а не по странице.
        "overday": len(overday_only(_waiting_live)),
        "overday_hours": OVERDAY_HOURS,
        "unread": sum(t["unread"] for t in all_threads),
    }


async def _none(*_a) -> list:
    return []


async def get_thread(pool, owner_id: int, peer_user_id: int, limit: int = 200,
                     sources: tuple | None = None) -> dict:
    """Вся переписка с человеком из всех источников одной лентой.

    sources — только эти источники (SRC_*). Без него лента общая и обрезается
    до limit ПОСЛЕ слияния: у человека, которому много писали аккаунты флота,
    переписка с основным аккаунтом (Хранилище) вытеснялась из ленты, и
    подсказки CRM её не видели (20.12.2026)."""
    uid, pid = int(owner_id), int(peer_user_id)

    def want(src):
        return sources is None or src in sources

    fleet = await (_safe if want(SRC_FLEET) else _none)(pool,
        """SELECT account_id, msg_date, text_enc, peer_name, peer_username
             FROM inbox_messages WHERE owner_id=$1 AND peer_user_id=$2
            ORDER BY msg_date DESC LIMIT 200""", uid, pid)
    vault = await (_safe if want(SRC_VAULT) else _none)(pool,
        """SELECT direction, COALESCE(msg_date, created_at) AS msg_date, text_enc,
                  peer_name, peer_username, media_type
             FROM vault_messages WHERE owner_id=$1 AND chat_id=$2 AND NOT is_deleted
            ORDER BY COALESCE(msg_date, created_at) DESC LIMIT 200""", uid, pid)
    opted_out = False
    try:
        from services import contact_opt_out as _coo
        opted_out = await _coo.is_opted_out(pool, uid, str(int(pid)))
    except Exception:
        log.warning("unified_inbox: реестр «не писать» не прочитан", exc_info=True)
    origin = None
    try:
        from services import campaign_origin as _co
        origin = await _co.for_peer(pool, uid, pid)
    except Exception:
        log.warning("unified_inbox: происхождение разговора не прочитано", exc_info=True)
    night = None
    try:
        from services import peer_night as _pn
        got = await _pn.night_for(pool, uid, [pid])
        night = got.get(int(pid))
    except Exception:
        log.warning("unified_inbox: ночь собеседника не посчитана", exc_info=True)
    for r in fleet + vault:
        r["text"] = _decrypt(r.pop("text_enc", None))
    bots = await (_safe if want(SRC_BOT) else _none)(pool,
        """SELECT d.bot_id, b.username AS bot_username, d.history, d.last_at
             FROM bot_sales_dialogs d LEFT JOIN managed_bots b ON b.bot_id = d.bot_id
            WHERE d.owner_id=$1 AND d.customer_chat_id=$2""", uid, pid)
    for r in bots:
        r["history"] = _as_list(r.get("history"))
    relay = await (_safe if want(SRC_RELAY) else _none)(pool,
        """SELECT m.direction, m.text, m.created_at, s.bot_id, b.username AS bot_username,
                  s.first_name AS peer_name, s.username AS peer_username
             FROM relay_messages m
             JOIN relay_sessions s ON s.id = m.session_id
             JOIN managed_bots b ON b.bot_id = s.bot_id
            WHERE b.added_by=$1 AND s.user_id=$2
            ORDER BY m.created_at DESC LIMIT 200""", uid, pid)
    name = username = ""
    # Имя человека берём из ЛЮБОГО источника разговора, не только из флота и
    # Хранилища: покупатель, который писал только релею бота, приходил в
    # переписку безымянным, а заведённая из такого разговора карточка
    # называлась бы «Без имени».
    for r in fleet + vault + relay:
        name = name or (r.get("peer_name") or "")
        username = username or (r.get("peer_username") or "")
    cid = None
    row = await _safe(pool,
        "SELECT id, display_name, first_name, username FROM unified_contacts "
        "WHERE owner_id=$1 AND telegram_user_id=$2 LIMIT 1", uid, pid)
    if row:
        cid = str(row[0]["id"])
        name = name or row[0].get("display_name") or row[0].get("first_name") or ""
        username = username or row[0].get("username") or ""
    # Кто это: стадия, сумма сделки, срок напоминания. Оператор отвечал,
    # не зная контекста — карточка была в двух тапах, и на разборе очереди
    # в них не ходят. Сумма идёт СО СВОЕЙ валютой: складывать валюты нельзя.
    crm = None
    if cid:
        try:
            rows = await _safe(pool,
                "SELECT stage, deal_value, currency, next_reminder_at, "
                "next_reminder_text FROM contact_crm "
                "WHERE owner_id=$1 AND contact_id=$2::uuid LIMIT 1", uid, cid)
            if rows:
                r0 = dict(rows[0])
                val = float(r0.get("deal_value") or 0)
                crm = {
                    "stage": r0.get("stage") or None,
                    "deal_value": val or None,
                    "currency": (r0.get("currency") or "").strip() or None,
                    "next_reminder_at": _iso_v(r0.get("next_reminder_at")),
                    "next_reminder_text": (r0.get("next_reminder_text") or "").strip()
                                          or None,
                }
        except Exception:
            log.warning("unified_inbox: карточка CRM не прочитана", exc_info=True)

    # Что человек у нас покупал. Стадия сделки из карточки не говорит ни про
    # оплаченные заказы, ни про висящий счёт: покупателю с неоплаченным счётом
    # отвечали как незнакомцу (services/customer_orders).
    orders = None
    try:
        from services import customer_orders as _co

        orders = await _co.for_peer(pool, uid, pid)
        if orders:
            orders = {**orders,
                      "last_paid_at": _iso_v(orders.get("last_paid_at")),
                      "oldest_invoice_at": _iso_v(orders.get("oldest_invoice_at")),
                      "reminded_at": _iso_v(orders.get("reminded_at")),
                      "note": _co.note(orders),
                      "overdue": _co.overdue(orders)}
    except Exception:
        log.warning("unified_inbox: заказы покупателя не прочитаны", exc_info=True)

    msgs = merge_messages(fleet, vault, bots, limit=limit, relay=relay)
    # Просьба больше не писать приходит текстом в ЛС, в очереди из сотен
    # разговоров, и пропущенная стоит дороже всего: следующая рассылка уйдёт
    # тому, кто просил её прекратить. Мерка только НАХОДИТ фразу; в реестр
    # по-прежнему вносит тап оператора (services/refusal_words).
    refusal = None
    try:
        from services import refusal_words as _rw
        refusal = _rw.found_in(msgs)
        if refusal:
            refusal = {**refusal, "at": _iso_v(refusal.get("at")),
                       "note": _rw.note(refusal, opted_out)}
    except Exception:
        log.warning("unified_inbox: просьба не писать не проверена", exc_info=True)
    return {
        "peer_user_id": pid, "name": name, "username": username, "contact_id": cid,
        "messages": [{**m, "at": _iso_v(m["at"])} for m in msgs],
        # Каждый источник взят с потолком 200: достигнут хоть один — ранние
        # сообщения в ленту не попали, и экран обязан это сказать.
        "truncated": any(len(x) >= 200 for x in (fleet, vault, relay))
                     or len(msgs) >= int(limit),
        # Сколько человек ждёт ответа: в строке списка это видно по значку, а
        # внутри переписки до сих пор пропадало — оператор открывал забытого
        # со вчера и не отличал его от написавшего минуту назад.
        "waiting": waiting_for(msgs),
        # Ночь у собеседника. В строке списка это видно по метке, но отвечают
        # ОТСЮДА: нажатие «Отправить» в три ночи по его часам будит человека
        # уведомлением. Ключа нет вовсе, когда время не набрали: экран тогда
        # молчит, а не выдаёт «у него день» за знание (services/peer_night).
        **({"night": night} if night is not None else {}),
        **({"origin": origin} if origin else {}),
        # Человек в реестре «не писать»: экран обязан это показать, иначе
        # оператор отметит отказ второй раз или напишет тому, кто просил не
        # писать (services/contact_opt_out).
        "opted_out": opted_out,
        # Ключа нет вовсе, когда просьбы не нашли: пустой ключ на экране
        # читался бы как «проверено, просьб не было», а мерка берёт только
        # недвусмысленные фразы и молчит про остальные.
        **({"refusal": refusal} if refusal else {}),
        # Ключа нет вовсе, когда карточки нет или она не прочиталась: пустая
        # карточка на экране читалась бы как «сделок нет».
        **({"crm": crm} if crm else {}),
        # Ключа нет вовсе, когда заказов нет ИЛИ база не ответила: пустая
        # сводка читалась бы как «ничего не покупал», а это ложь про
        # покупателя.
        **({"orders": orders} if orders else {}),
    }


def _as_list(v):
    if isinstance(v, list):
        return v
    if isinstance(v, str) and v:
        try:
            import json
            x = json.loads(v)
            return x if isinstance(x, list) else []
        except ValueError:
            return []
    return []


def _iso_v(v):
    return v.isoformat() if hasattr(v, "isoformat") else v


def _iso(t: dict) -> dict:
    out = {**t, "last_at": _iso_v(t.get("last_at"))}
    # Срок откладывания — тоже время: без этого в JSON уехал бы datetime, и
    # ответ упал бы целиком вместо строки «вернётся завтра».
    if "snoozed_until" in out:
        out["snoozed_until"] = _iso_v(out["snoozed_until"])
    return out
