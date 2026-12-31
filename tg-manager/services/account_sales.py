"""Менеджер продаж на подключённом аккаунте Telegram (не только на боте).

ЗАЧЕМ. Персону продавца (services/bot_sales_persona) можно было назначить
только боту: она отвечала в личке бота. Владелец просил (19.12.2026), чтобы тот
же менеджер работал и с аккаунтом, подключённым к Infragram, — в его личных
сообщениях и в выбранных чатах.

КАК ПРИХОДЯТ СООБЩЕНИЯ. Бота опрашивает auto_responder, а аккаунт держит
постоянное подключение — services/audience_listener (MTProto сам присылает
новые сообщения). Назначение персоны аккаунту включает ему этот приём
(`tg_accounts.listener_enabled`), слушатель зовёт `on_incoming` и
`on_outgoing`. Ответ уходит ТЕМ ЖЕ клиентом слушателя
(`audience_listener.client_for`): второе подключение той же сессии —
AUTH_KEY_DUPLICATED и потерянный аккаунт. Нет живого клиента — не отвечаем.

ГДЕ ОТВЕЧАЕТ (настройки персоны):
  • account_all_dms       — во всех личных чатах;
  • account_chats         — в выбранных чатах (личных или группах): @имя,
                            ссылка t.me или ID;
  • account_skip_contacts — молчит с людьми из контактов аккаунта: это личный
                            аккаунт, и знакомые не должны попасть на продавца.
В группе отвечает только тому, кто обратился к аккаунту (упомянул или ответил
на его сообщение), — продавец, влезающий в каждую реплику чата, это спам.
Никогда: ботам, служебным сообщениям Telegram (коды входа), самому себе,
каналам-витринам.

ВЛАДЕЛЕЦ ОТВЕТИЛ САМ. Сообщение, ушедшее с аккаунта не от нас (владелец
написал с телефона), передаёт диалог человеку: менеджер не говорит поверх
него. Возвращается диалог тем же путём, что у бота, — через
sales_desk.AUTO_RETURN_HOURS тишины.

ЗАЩИТА ОТ БАНА. Это живой аккаунт, поэтому строже, чем у бота:
  • только ответ тому, кто написал первым, — сам менеджер первым не пишет
    (дожим и напоминания `sales_repeat`/`list_followup_due` берут только
    диалоги ботов: соединение с managed_bots);
  • потолок ответов в час на аккаунт (`REPLIES_PER_HOUR`) и пауза между
    сообщениями («печатает…» под длину текста, как у бота);
  • FloodWait / PeerFlood — пауза аккаунта и запись в пульс здоровья
    (flood_engine.note_flood), до конца паузы менеджер молчит;
  • аккаунт в карантине (`infra_memory.is_account_quarantined`) не отвечает.

ДИАЛОГИ И ЗАКАЗЫ лежат там же, где у бота (bot_sales_dialogs,
bot_sales_orders), с ключом bot_id = -account_id (`account_key`): id ботов
Telegram положительные, пересечься нечему, а весь ход продавца — заказ, память,
передача человеку, CRM — работает без копии.
"""
from __future__ import annotations

import asyncio
import html
import logging
import re
import time
from collections import deque
from typing import Any

log = logging.getLogger(__name__)

# Потолок ответов менеджера в час с одного аккаунта. Отвечать тем, кто написал
# первым, Telegram за спам не считает, но поток в сотни сообщений в час с
# личного аккаунта — сигнал автоматизации.
REPLIES_PER_HOUR = 40
# Сколько после нашей отправки «исходящее» в этом чате считаем своим эхом, а
# не ответом владельца (в группах Telegram присылает своё же сообщение событием).
OUR_ECHO_WINDOW_S = 20.0
# Пауза после PeerFlood: Telegram запретил писать — ждём час, не долбим.
PEER_FLOOD_PAUSE_S = 3600
# Служебные отправители: коды входа Telegram и уведомления. Не отвечать никогда.
SERVICE_USER_IDS = frozenset({777000, 42777})
MAX_CHATS = 100
SCOPE_TTL_S = 20.0
SEND_TIMEOUT_S = 20.0

_USERNAME_RE = re.compile(r"^[a-z][a-z0-9_]{3,31}$")
_TME_C_RE = re.compile(r"^(?:https?://)?(?:t|telegram)\.me/c/(\d+)(?:/.*)?$", re.I)
_TME_RE = re.compile(r"^(?:https?://)?(?:t|telegram)\.me/([^/?#]+)(?:[/?#].*)?$", re.I)

# Состояние ниже — в памяти процесса, и это верно: отвечать может только
# процесс, который держит клиента аккаунта (audience_listener._listening).
_scope_cache: dict[int, tuple[float, dict | None]] = {}
_locks: dict[tuple[int, int], asyncio.Lock] = {}
_sent: dict[int, deque] = {}
_paused_until: dict[int, float] = {}
_our_sends: dict[tuple[int, int], float] = {}
_tasks: set[asyncio.Task] = set()


# ── Чистые помощники ─────────────────────────────────────────────────────────

def account_key(account_id: int) -> int:
    """Ключ диалогов и заказов аккаунта в таблицах продавца (bot_id). ЧИСТАЯ."""
    return -abs(int(account_id))


def is_account_key(bot_id) -> bool:
    try:
        return int(bot_id) < 0
    except (TypeError, ValueError):
        return False


def parse_chat_refs(raw: Any) -> list[str]:
    """Список чатов из формы → одна форма: имя без @ в нижнем регистре или ID
    строкой. Принимает список или текст (через перенос строки, запятую,
    пробел). Непонятное — ValueError с русским текстом. ЧИСТАЯ."""
    if raw is None:
        return []
    if isinstance(raw, str):
        tokens = re.split(r"[\s,;]+", raw)
    elif isinstance(raw, (list, tuple)):
        tokens = [str(t) for t in raw]
    else:
        raise ValueError("Чаты: ожидается список")
    out: list[str] = []
    for tok in tokens:
        t = (tok or "").strip()
        if not t:
            continue
        m = _TME_C_RE.match(t)
        if m:
            ref = "-100" + m.group(1)
        else:
            m = _TME_RE.match(t)
            name = m.group(1) if m else t
            if name.startswith("+") or name.lower() == "joinchat":
                raise ValueError(
                    f"«{t}» — ссылка-приглашение, по ней чат не узнать. "
                    "Укажите @имя или ID чата")
            if re.fullmatch(r"-?\d{1,20}", name):
                ref = str(int(name))
            else:
                name = name.lstrip("@").lower()
                if not _USERNAME_RE.match(name):
                    raise ValueError(
                        f"Не понял чат «{t}»: укажите @имя, ссылку t.me или ID")
                ref = name
        if ref not in out:
            out.append(ref)
        if len(out) > MAX_CHATS:
            raise ValueError(f"Чатов можно указать не больше {MAX_CHATS}")
    return out


def _chat_keys(chat_id, username) -> set[str]:
    """Под какими записями из account_chats узнаётся этот чат. ЧИСТАЯ.
    Супергруппа в Telethon — -100XXXX, а человек мог вписать XXXX или -XXXX."""
    keys: set[str] = set()
    if chat_id is not None:
        try:
            cid = int(chat_id)
        except (TypeError, ValueError):
            cid = None
        if cid is not None:
            keys.add(str(cid))
            keys.add(str(abs(cid)))
            s = str(abs(cid))
            if cid < 0 and s.startswith("100") and len(s) > 3:
                keys.add(s[3:])
                keys.add("-" + s[3:])
    if username:
        keys.add(str(username).lstrip("@").lower())
    return keys


def _chats(persona: dict) -> list[str]:
    raw = persona.get("account_chats") or []
    if isinstance(raw, str):
        import json
        try:
            raw = json.loads(raw or "[]")
        except ValueError:
            raw = []
    return [str(x) for x in raw if x is not None] if isinstance(raw, list) else []


def should_answer(persona: dict, *, is_private: bool, is_group: bool,
                  chat_id, chat_username: str | None, sender_id,
                  sender_username: str | None, sender_is_bot: bool,
                  sender_is_contact: bool, sender_is_self: bool,
                  mentioned: bool) -> tuple[bool, str]:
    """Отвечать ли менеджеру на это сообщение. (да/нет, причина). ЧИСТАЯ."""
    if not persona or not persona.get("is_active") or not persona.get("account_id"):
        return False, "нет активного менеджера"
    try:
        sid = int(sender_id) if sender_id is not None else None
    except (TypeError, ValueError):
        sid = None
    if sid is None:
        return False, "отправитель неизвестен"
    if sender_is_self:
        return False, "своё сообщение"
    if sid in SERVICE_USER_IDS:
        return False, "служебное сообщение Telegram"
    if sender_is_bot:
        return False, "пишет бот"
    chats = set(_chats(persona))
    if is_private:
        listed = bool(_chat_keys(sid, sender_username) & chats)
        if not (listed or persona.get("account_all_dms", True)):
            return False, "личный чат не выбран"
        # Контакт пропускаем, даже если чат выбран всеми ЛС; вписан руками — отвечаем.
        if sender_is_contact and persona.get("account_skip_contacts", True) and not listed:
            return False, "человек из контактов"
        return True, "личный чат"
    if not is_group:
        return False, "канал"
    if not (_chat_keys(chat_id, chat_username) & chats):
        return False, "чат не выбран"
    if not mentioned:
        return False, "к аккаунту не обращались"
    if sender_is_contact and persona.get("account_skip_contacts", True):
        return False, "человек из контактов"
    return True, "выбранный чат"


# ── Темп и паузы (процесс, который держит клиента аккаунта) ──────────────────

def _prune(dq: deque, now: float) -> None:
    while dq and now - dq[0] > 3600:
        dq.popleft()


def hourly_left(account_id: int, now: float | None = None) -> int:
    now = time.monotonic() if now is None else now
    dq = _sent.setdefault(int(account_id), deque())
    _prune(dq, now)
    return max(0, REPLIES_PER_HOUR - len(dq))


def _note_sent(account_id: int, chat_id: int) -> None:
    now = time.monotonic()
    _sent.setdefault(int(account_id), deque()).append(now)
    _our_sends[(int(account_id), int(chat_id))] = now


def _mark_sending(account_id: int, chat_id: int) -> None:
    _our_sends[(int(account_id), int(chat_id))] = time.monotonic()


def is_our_echo(account_id: int, chat_id: int, now: float | None = None) -> bool:
    ts = _our_sends.get((int(account_id), int(chat_id)))
    now = time.monotonic() if now is None else now
    return ts is not None and now - ts < OUR_ECHO_WINDOW_S


def paused_for(account_id: int, now: float | None = None) -> float:
    until = _paused_until.get(int(account_id))
    now = time.monotonic() if now is None else now
    if until is None or until <= now:
        _paused_until.pop(int(account_id), None)
        return 0.0
    return until - now


def _pause(account_id: int, seconds: float) -> None:
    _paused_until[int(account_id)] = time.monotonic() + max(1.0, float(seconds))


def _reset_for_tests() -> None:
    _scope_cache.clear()
    _locks.clear()
    _sent.clear()
    _paused_until.clear()
    _our_sends.clear()


# ── База ─────────────────────────────────────────────────────────────────────

async def persona_for_account(pool, account_id: int, *, fresh: bool = False) -> dict | None:
    """Активная персона аккаунта. Короткий кэш: в выбранных группах сообщений
    много, а запрос на каждое — лишняя нагрузка на базу."""
    from services import bot_sales_persona as bsp
    aid = int(account_id)
    now = time.monotonic()
    hit = _scope_cache.get(aid)
    if not fresh and hit and now - hit[0] < SCOPE_TTL_S:
        return hit[1]
    p = await bsp.get_persona_for_account(pool, aid)
    if p is not None:
        p["_business"] = await business_route(pool, aid)
    _scope_cache[aid] = (now, p)
    return p


async def business_route(pool, account_id: int) -> dict | None:
    """Подключён ли бот Infragram бизнес-ботом аккаунта с правом отвечать
    (services/account_business_bot). Тогда личные сообщения аккаунта приходят
    боту (business_message), и менеджер отвечает через Bot API — без
    постоянного подключения сессии. Сбой чтения — None (путь слушателя)."""
    from services.logger import log_exc_swallow
    try:
        row = await pool.fetchrow(
            "SELECT connection_id FROM account_business_bot WHERE account_id=$1 "
            "AND status='connected' AND can_reply AND connection_id IS NOT NULL",
            int(account_id))
    except Exception:
        log_exc_swallow(log, f"account_sales: бизнес-подключение acc={account_id}")
        return None
    return {"connection_id": str(row["connection_id"])} if row else None


def forget_account(account_id: int) -> None:
    """Сбросить кэш персоны аккаунта (после назначения/снятия в этом процессе)."""
    _scope_cache.pop(int(account_id), None)


_ACC_FIELDS = (
    "a.id, a.phone, a.username, a.first_name, a.listener_enabled, "
    "a.listener_state, a.listener_reason, a.listener_state_at, a.listener_connected_at, "
    "bb.status AS business_status, bb.can_reply AS business_can_reply, "
    "bb.reason AS business_reason, (bb.connection_id IS NOT NULL) AS business_linked"
)
# Аккаунт пригоден для менеджера: живой, с непустой сессией, не в бане.
_ACC_WHERE = (
    "a.owner_id=$1 AND a.is_active AND a.session_str IS NOT NULL "
    "AND btrim(a.session_str, CHR(9)||CHR(10)||CHR(13)||' ') <> '' "
    "AND COALESCE(a.acc_status, 'active')='active'"
)
ACCOUNTS_PAGE = 200


def _acc_item(row) -> dict:
    from services.lead_desk import account_label
    d = dict(row)
    item = {"id": int(d["id"]), "label": account_label(d),
            "listening": bool(d.get("listener_enabled")), **_reception(d)}
    item["status_lines"] = status_lines(d)
    return item


async def accounts_page(pool, owner_id: int, *, search: str = "",
                        limit: int = ACCOUNTS_PAGE, offset: int = 0,
                        include_ids=()) -> dict:
    """Страница аккаунтов, которым можно назначить менеджера, и сколько их всего.

    Парк у владельца бывает в тысячи аккаунтов, а в форму влезает окно. Поэтому
    отдаём окно ВМЕСТЕ с `total`: экран обязан сказать, что показано не всё, и
    дать поиск по оставшимся — иначе аккаунт за краем окна назначить нельзя, и
    владелец об этом даже не узнает.

    `include_ids` — те, кто уже привязан к менеджеру. Они попадают в ответ
    всегда, где бы ни стояли в общем порядке: иначе форма открылась бы без их
    галочек и сохранение молча сняло бы привязку.
    """
    owner = int(owner_id)
    limit = max(1, min(int(limit or ACCOUNTS_PAGE), 500))
    offset = max(0, int(offset or 0))
    q = (search or "").strip()[:100]
    args: list = [owner]
    where = _ACC_WHERE
    if q:
        args.append(f"%{q}%")
        where += (f" AND (a.phone ILIKE ${len(args)} OR a.username ILIKE ${len(args)}"
                  f" OR a.first_name ILIKE ${len(args)})")
    total = int(await pool.fetchval(
        f"SELECT COUNT(*) FROM tg_accounts a WHERE {where}", *args) or 0)
    rows = await pool.fetch(
        f"SELECT {_ACC_FIELDS} FROM tg_accounts a "
        f"LEFT JOIN account_business_bot bb ON bb.account_id = a.id "
        f"WHERE {where} ORDER BY a.id LIMIT {limit} OFFSET {offset}", *args)
    items = [_acc_item(r) for r in rows or ()]
    keep = [int(i) for i in (include_ids or ()) if str(i).lstrip("-").isdigit()]
    missing = [i for i in keep if all(i != it["id"] for it in items)]
    if missing:
        extra = await pool.fetch(
            f"SELECT {_ACC_FIELDS} FROM tg_accounts a "
            f"LEFT JOIN account_business_bot bb ON bb.account_id = a.id "
            f"WHERE a.owner_id=$1 AND a.id = ANY($2::bigint[]) ORDER BY a.id",
            owner, missing[:200])
        items = [_acc_item(r) for r in extra or ()] + items
    return {"items": items, "total": total,
            "has_more": offset + len(rows or ()) < total}


async def accounts_for_owner(pool, owner_id: int) -> list[dict]:
    """Аккаунты владельца, которым можно назначить менеджера: активные, с сессией."""
    return (await accounts_page(pool, owner_id))["items"]


def status_lines(row: dict) -> list[str]:
    """Как сейчас до менеджера доходят сообщения аккаунта — словами для экрана.
    ЧИСТАЯ. Два пути: бизнес-бот Infragram (личные чаты, без сессии) и
    постоянное подключение слушателя (личные и выбранные группы)."""
    lines: list[str] = []
    bs = row.get("business_status")
    if bs == "connected" and row.get("business_can_reply") and row.get("business_linked"):
        lines.append("✅ Личные сообщения: отвечает через бизнес-бота Infragram")
    elif bs == "connected" and not row.get("business_can_reply"):
        lines.append("⚠️ Бизнес-бот подключён без права отвечать — включите право "
                     "в настройках Telegram для бизнеса")
    elif bs:
        from services import account_business_bot as bb
        reason = (row.get("business_reason") or "").strip()
        lines.append("ℹ️ Бизнес-бот Infragram: " + bb.TITLES.get(bs, bs)
                     + (f". {reason[:160]}" if reason else ""))
    st = row.get("listener_state")
    why = (row.get("listener_reason") or "").strip()
    if st == "connected":
        lines.append("✅ Приём сообщений через подключение аккаунта работает")
    elif st == "waiting":
        lines.append("⏳ Приём сообщений ждёт: " + (why or "аккаунт занят другой работой"))
    elif st == "failed":
        lines.append("⚠️ Приём сообщений не подключился: " + (why or "ошибка подключения"))
    elif row.get("listener_enabled"):
        lines.append("⏳ Приём сообщений ещё не подключался — проверьте через минуту")
    return lines


def _reception(row: dict) -> dict:
    """Принимает ли аккаунт сообщения на деле (след слушателя, schema_v502).

    "listening" выше — только желание слушать. Подключение живёт в памяти
    процесса слушателя, а экран мини-аппа — в другом, поэтому правда — здесь:
    reception — connected | waiting | failed | None (слушатель не брал),
    reception_reason — почему ждёт или не подключился."""
    def _iso(v):
        return v.isoformat() if v is not None and hasattr(v, "isoformat") else None
    return {"reception": row.get("listener_state"),
            "reception_reason": row.get("listener_reason") or "",
            "reception_at": _iso(row.get("listener_state_at")),
            "connected_at": _iso(row.get("listener_connected_at"))}


async def _mark_human_took_over(pool, owner_id: int, account_id: int,
                                customer_id: int) -> None:
    """Владелец сам написал клиенту с аккаунта: диалог у человека. Диалога
    ещё нет (владелец начал переписку первым) — заводим его сразу у человека,
    иначе на ответ клиента менеджер влез бы в чужой разговор."""
    key = account_key(account_id)
    await pool.execute(
        "INSERT INTO bot_sales_dialogs(bot_id, customer_chat_id, owner_id, persona_id, "
        "  handed_off, handed_off_at, stage, assigned_user_id) "
        "VALUES ($1, $2, $3, COALESCE((SELECT id FROM bot_sales_personas WHERE account_id=$4 "
        "  AND owner_id=$3 AND is_active LIMIT 1), (SELECT persona_id FROM sales_persona_extra "
        "  WHERE kind='account' AND target_id=$4 AND owner_id=$3)), TRUE, now(), 'handoff', $3) "
        "ON CONFLICT (bot_id, customer_chat_id) DO UPDATE SET handed_off=TRUE, "
        "  assigned_user_id=COALESCE(bot_sales_dialogs.assigned_user_id, $3), "
        "  handed_off_at=COALESCE(CASE WHEN bot_sales_dialogs.handed_off "
        "    THEN bot_sales_dialogs.handed_off_at END, now()), "
        "  stage='handoff', last_at=now() "
        "WHERE bot_sales_dialogs.owner_id=$3",
        key, int(customer_id), int(owner_id), int(account_id))


# ── События слушателя ────────────────────────────────────────────────────────

def _spawn(coro) -> None:
    task = asyncio.ensure_future(coro)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def on_incoming(pool, bot, owner_id: int, account_id: int, event) -> bool:
    """Новое входящее сообщение на аккаунте (зовёт audience_listener).

    Решает, отвечать ли, и ставит ответ отдельной задачей: «печатает…» и
    модель занимают секунды, а обработчик событий клиента ждать их не должен.
    True — ответ поставлен."""
    from services.logger import log_exc_swallow
    try:
        msg = getattr(event, "message", None)
        text = (getattr(msg, "message", None) or "").strip()
        if not text:
            return False
        persona = await persona_for_account(pool, account_id)
        if not persona or int(persona.get("owner_id") or 0) != int(owner_id):
            return False
        is_private = bool(getattr(event, "is_private", False))
        is_group = bool(getattr(event, "is_group", False))
        if is_private and persona.get("_business"):
            # Личку этого аккаунта ведёт бизнес-бот (on_business_message):
            # второй ответ тем же клиентам отсюда был бы дублем.
            return False
        try:
            sender = await event.get_sender()
        except Exception:
            sender = None
        chat_username = None
        if not is_private and is_group:
            try:
                chat = await event.get_chat()
                chat_username = getattr(chat, "username", None)
            except Exception:
                chat_username = None
        ok, why = should_answer(
            persona, is_private=is_private, is_group=is_group,
            chat_id=getattr(event, "chat_id", None), chat_username=chat_username,
            sender_id=getattr(event, "sender_id", None) or getattr(sender, "id", None),
            sender_username=getattr(sender, "username", None),
            sender_is_bot=bool(getattr(sender, "bot", False)),
            sender_is_contact=bool(getattr(sender, "contact", False)),
            sender_is_self=bool(getattr(sender, "is_self", False)),
            mentioned=bool(getattr(event, "mentioned", False)
                           or getattr(msg, "mentioned", False)))
        if not ok:
            # Личное сообщение, на которое менеджер не ответил, — то, о чём
            # владелец спросит «почему молчит», поэтому INFO. В группах молчание
            # — обычное дело (чат не выбран, к аккаунту не обращались): там DEBUG.
            (log.info if is_private else log.debug)(
                "account_sales: acc=%s молчит: %s", account_id, why)
            return False
        _spawn(answer(pool, bot, int(owner_id), int(account_id), event, sender, text,
                      is_private=is_private))
        return True
    except Exception:
        log_exc_swallow(log, f"account_sales: входящее acc={account_id}")
        return False


async def on_outgoing(pool, owner_id: int, account_id: int, event) -> bool:
    """Сообщение ушло с аккаунта. Не наше — значит, владелец ответил сам:
    диалог переходит к человеку. True — отметили."""
    from services.logger import log_exc_swallow
    try:
        if not getattr(event, "is_private", False):
            return False
        chat_id = getattr(event, "chat_id", None)
        if chat_id is None or is_our_echo(account_id, int(chat_id)):
            return False
        persona = await persona_for_account(pool, account_id)
        if not persona or int(persona.get("owner_id") or 0) != int(owner_id):
            return False
        if int(chat_id) in SERVICE_USER_IDS:
            return False
        if persona.get("_business"):
            # Ответы бизнес-бота слушатель видит исходящими с аккаунта; кто
            # написал на деле, знает только апдейт бота (sender_business_bot).
            return False
        await _mark_human_took_over(pool, owner_id, account_id, int(chat_id))
        return True
    except Exception:
        log_exc_swallow(log, f"account_sales: исходящее acc={account_id}")
        return False


def _display_name(sender) -> str:
    return " ".join(x for x in (getattr(sender, "first_name", None),
                                getattr(sender, "last_name", None)) if x) or ""


async def note_outcome(pool, owner_id: int, account_id: int, status: str, code: str,
                       reason: str = "") -> None:
    """Итог хода менеджера на аккаунте в account_sales_outcomes (S1, A3):
    счётчик по дню, статусу и коду. Его читает отчёт о сбоях: «клиенту не
    ответили» больше не остаётся только в логе процесса. Сбой записи ответ
    не роняет."""
    from services.logger import log_exc_swallow
    try:
        await pool.execute(
            "INSERT INTO account_sales_outcomes(owner_id, account_id, status, code, last_reason) "
            "VALUES($1, $2, $3, $4, NULLIF($5, '')) "
            "ON CONFLICT (owner_id, account_id, day, status, code) DO UPDATE "
            "SET n = account_sales_outcomes.n + 1, updated_at = now(), "
            "last_reason = COALESCE(EXCLUDED.last_reason, account_sales_outcomes.last_reason)",
            int(owner_id), int(account_id), status, code, (reason or "")[:300])
    except Exception:
        log_exc_swallow(log, f"account_sales: итог хода acc={account_id}")


async def answer(pool, bot, owner_id: int, account_id: int, event, sender, text: str,
                 *, is_private: bool) -> dict | None:
    """Ход менеджера и доставка ответа клиентом слушателя. Возвращает итог хода
    продавца (или None, если отвечать не стали)."""
    from services.logger import log_exc_swallow
    chat_id = int(getattr(event, "chat_id", 0) or 0)
    customer = int(getattr(event, "sender_id", None) or getattr(sender, "id", 0) or 0)
    if not chat_id or not customer:
        return None
    from services import outcome_codes as oc
    lock = _locks.setdefault((int(account_id), chat_id), asyncio.Lock())
    async with lock:
        try:
            from services import audience_listener
            client = audience_listener.client_for(account_id)
            if client is None:
                # Второе подключение той же сессии убивает ключ — без живого
                # клиента слушателя не отвечаем вовсе.
                log.warning("account_sales: acc=%s — нет живого подключения слушателя, "
                            "клиенту %s не ответили", account_id, customer)
                await note_outcome(pool, owner_id, account_id, "error", oc.ERROR,
                                   "Аккаунт не подключён к приёму сообщений — клиенту не ответили")
                return None
            if paused_for(account_id) > 0:
                log.info("account_sales: acc=%s на паузе Telegram ещё %ss — менеджер молчит",
                         account_id, int(paused_for(account_id)))
                await note_outcome(pool, owner_id, account_id, "error", oc.FLOOD_WAIT,
                                   "Пауза Telegram у аккаунта — клиенту не ответили")
                return None
            from services import infra_memory
            if await infra_memory.is_account_quarantined(pool, int(account_id)):
                log.info("account_sales: acc=%s в карантине — менеджер молчит", account_id)
                await note_outcome(pool, owner_id, account_id, "error", oc.DEFERRED,
                                   "Аккаунт отдыхает после ограничения — клиенту не ответили")
                return None
            # Назначение могли снять, пока сообщение ждало очереди: перечитать.
            persona = await persona_for_account(pool, account_id, fresh=True)
            if not persona or int(persona.get("owner_id") or 0) != int(owner_id):
                return None
            if hourly_left(account_id) <= 0:
                log.warning("account_sales: acc=%s — потолок %s ответов в час, клиент %s "
                            "подождёт", account_id, REPLIES_PER_HOUR, customer)
                await note_outcome(pool, owner_id, account_id, "error", oc.DEFERRED,
                                   f"Потолок {REPLIES_PER_HOUR} ответов в час — клиенту не ответили")
                return None
            from services import bot_sales_persona as bsp
            res = await bsp.handle_incoming(
                pool, account_key(account_id), int(owner_id), customer, text,
                username=(getattr(sender, "username", None) or ""),
                name=_display_name(sender), persona=persona)
            if not res or res.get("silent"):
                return res
            reply = res.get("reply") or ""
            if reply:
                failed: list[str] = []
                sent = await _deliver(pool, client, event, account_id, chat_id, reply,
                                      reply_to=None if is_private else getattr(
                                          getattr(event, "message", None), "id", None),
                                      failed=failed)
                if sent:
                    await note_outcome(pool, owner_id, account_id, "ok", oc.OK)
                else:
                    why = failed[0] if failed else "пауза или потолок ответов"
                    await note_outcome(pool, owner_id, account_id, "error",
                                       oc.classify_message(why),
                                       f"Ответ клиенту не ушёл: {why}")
            await _after_turn(pool, bot, res, owner_id=owner_id, account_id=account_id,
                              customer=customer, sender=sender, text=text)
            return res
        except Exception as exc:
            log_exc_swallow(log, f"account_sales: ответ acc={account_id} chat={chat_id}")
            await note_outcome(pool, owner_id, account_id, "error", oc.ERROR,
                               f"Ход менеджера сорвался: {type(exc).__name__}")

            async def _send(line: str) -> int:
                return await _deliver(pool, client, event, account_id, chat_id, line)
            await _rescue(pool, bot, owner_id=owner_id, account_id=account_id,
                          customer=customer, sender=sender, text=text, send=_send)
            return None


async def _deliver(pool, client, event, account_id: int, chat_id: int, reply: str,
                   *, reply_to=None, failed: list | None = None) -> int:
    """«Прочитал» → «печатает…» → короткие реплики. Возвращает, сколько ушло."""
    from services import bot_sales_persona as bsp
    from services import flood_engine
    try:
        peer = await event.get_input_chat()
    except Exception:
        peer = chat_id
    try:
        await asyncio.wait_for(client.send_read_acknowledge(
            peer, max_id=getattr(getattr(event, "message", None), "id", None) or 0),
            timeout=10)
    except Exception:
        log.debug("account_sales: отметка «прочитано» не ушла acc=%s", account_id)
    sent = 0
    for i, chunk in enumerate(bsp.split_reply(reply)):
        if paused_for(account_id) > 0 or hourly_left(account_id) <= 0:
            break
        try:
            async with client.action(peer, "typing"):
                await asyncio.sleep(bsp.typing_delay(chunk))
        except Exception:
            await asyncio.sleep(bsp.typing_delay(chunk))
        _mark_sending(account_id, chat_id)
        try:
            await asyncio.wait_for(
                client.send_message(peer, chunk, reply_to=reply_to if i == 0 else None),
                timeout=SEND_TIMEOUT_S)
        except Exception as exc:
            name = type(exc).__name__
            if failed is not None:
                failed.append(f"{name}: {exc}"[:200])
            if "PeerFlood" in name or "PEER_FLOOD" in str(exc):
                _pause(account_id, PEER_FLOOD_PAUSE_S)
                log.warning("account_sales: acc=%s PeerFlood — менеджер молчит час", account_id)
            else:
                secs = await flood_engine.note_flood(pool, account_id, exc,
                                                     action_type="sales_reply")
                if secs:
                    _pause(account_id, secs)
                    log.warning("account_sales: acc=%s FloodWait %ss — пауза", account_id, secs)
                else:
                    log.info("account_sales: ответ не ушёл acc=%s: %s", account_id, name)
            break
        _note_sent(account_id, chat_id)
        sent += 1
    return sent


def _account_label_html(acc: dict | None, account_id: int) -> str:
    from services.lead_desk import account_label
    return html.escape(account_label(dict(acc or {"id": account_id})))


RESCUE_LINE = "Секунду, передаю специалисту, он ответит здесь же."


async def _rescue(pool, bot, *, owner_id: int, account_id: int, customer: int, sender,
                  text: str, send) -> None:
    """Ход менеджера сорвался: клиент не должен остаться без ответа. Диалог —
    человеку (менеджер в нём замолкает), клиенту — одна строка, владельцу —
    карточка с сообщением клиента. Живая проверка 24.12.2026: после сбоя
    клиент писал в пустоту, а владелец ничего не знал."""
    from services.logger import log_exc_swallow
    try:
        await _mark_human_took_over(pool, owner_id, account_id, int(customer))
    except Exception:
        log_exc_swallow(log, f"account_sales: передача после сбоя acc={account_id}")
        return
    try:
        _mark_sending(account_id, int(customer))
        await send(RESCUE_LINE)
    except Exception:
        log_exc_swallow(log, f"account_sales: строка клиенту после сбоя acc={account_id}")
    await _after_turn(pool, bot, {"handoff": True, "rescued": True}, owner_id=owner_id,
                      account_id=account_id, customer=customer, sender=sender, text=text)


async def _after_turn(pool, bot, res: dict, *, owner_id: int, account_id: int,
                      customer: int, sender, text: str) -> None:
    """Владельцу — о передаче человеку и о подтверждённом заказе; заказ — в CRM.
    Отвечать клиенту владелец будет прямо с аккаунта, кнопки «ответить ботом»
    здесь не нужны."""
    from services.logger import log_exc_swallow
    from services.sales_desk import KIND_HEAD, order_event
    event_kind = order_event(res)
    if not (res.get("handoff") or event_kind):
        return
    try:
        from database import db
        acc = await pool.fetchrow(
            "SELECT id, phone, username, first_name FROM tg_accounts WHERE id=$1 AND owner_id=$2",
            int(account_id), int(owner_id))
        uname = getattr(sender, "username", None)
        who = ("@" + uname) if uname else (_display_name(sender) or f"ID {customer}")
        head = f"{_account_label_html(acc, account_id)} | 👤 {html.escape(who)}"
        if res.get("handoff"):
            from bot.callbacks import SalesDeskCb
            from services import sales_desk, sales_orders
            AUTO_RETURN_HOURS = sales_desk.AUTO_RETURN_HOURS
            # Что клиент уже выбрал, и ответ прямо из бота, если аккаунт подключён
            # бизнес-ботом (services/sales_desk.deliver_staff_text).
            order_line = await sales_orders.open_order_summary(
                pool, None, int(owner_id), account_key(account_id), int(customer))
            route = await sales_desk.account_reply_route(pool, int(owner_id), int(account_id))
            how = ("Напишите ответ здесь, в этой теме, или нажмите кнопку ниже: он уйдёт "
                   "клиенту от имени аккаунта." if route else
                   "Ответьте ему сами с этого аккаунта: бизнес-бот на нём не подключён.")
            title = ("⚠️ <b>Менеджер не смог ответить, клиент ждёт вас</b>"
                     if res.get("rescued") else "🙋 <b>Клиент просит живого человека</b>")
            msg = (title + "\n" + head +
                   f"\n<i>ID: {customer}</i>\n\n" + html.escape(text[:700]) +
                   ("\n\n" + html.escape(order_line) if order_line else "") +
                   f"\n\n<i>{how} Менеджер молчит в этом чате, пока вы ведёте разговор, "
                   f"и вернётся через {AUTO_RETURN_HOURS} ч тишины.</i>")
            from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
            row = [InlineKeyboardButton(
                text="↩️ Вернуть менеджеру",
                callback_data=SalesDeskCb(action="ret", b=account_key(account_id),
                                          u=int(customer)).pack())]
            if route:
                row.insert(0, InlineKeyboardButton(
                    text="✍️ Ответить клиенту",
                    callback_data=SalesDeskCb(action="to", b=account_key(account_id),
                                              u=int(customer)).pack()))
            kb = InlineKeyboardMarkup(inline_keyboard=[row])
            await db.notify_if_enabled(pool, bot, int(owner_id), "leads", msg,
                                       reply_markup=kb,
                                       dedup_key=f"acc_sales_handoff:{account_id}:{customer}",
                                       project=sales_desk.deal_project(
                                           account_key(account_id), int(customer),
                                           f"{who} · аккаунт"))
        if event_kind:
            msg = (f"<b>{KIND_HEAD[event_kind]}</b>\n" + head + f"\n<i>ID: {customer}</i>\n\n" +
                   html.escape((res.get("order_summary") or "")[:1500]))
            await db.notify_if_enabled(pool, bot, int(owner_id), "leads", msg,
                                       dedup_key=f"acc_sales_order:{int(res['order_id'])}" + (
                                           f":{event_kind}:{time.time_ns()}"
                                           if event_kind != "order" else ""),
                                       project=sales_desk.deal_project(
                                           account_key(account_id), int(customer),
                                           f"{who} · аккаунт"))
            if event_kind != "cancelled":
                await sales_desk.order_to_crm(pool, int(owner_id), int(res["order_id"]))
    except Exception:
        log_exc_swallow(log, f"account_sales: уведомление владельцу acc={account_id}")


# ── Путь через бизнес-бота (Telegram Business, services/account_business_bot) ─
#
# Бот Infragram подключён к аккаунту флота как «чат-бот» Telegram Business:
# личные сообщения аккаунта приходят главному боту апдейтом business_message,
# а ответ уходит sendMessage с business_connection_id — клиент видит его от
# имени аккаунта. Сессия аккаунта при этом не нужна вовсе: ни постоянного
# подключения, ни аренды у арбитра. Раньше такие апдейты (подключение флота)
# Хранилище отбрасывало, и до менеджера они не доходили (22–23.12.2026).
#
# Чего путь не умеет: группы (бизнес-бот видит только личные чаты — их ведёт
# слушатель) и «в контактах ли человек» (Bot API этого не сообщает) — это
# берём из синхронизации книги контактов аккаунта (contact_sources).

async def business_account(pool, connection_id: str | None) -> dict | None:
    """Аккаунт флота по business_connection_id. None — это не подключение флота."""
    if not connection_id:
        return None
    row = await pool.fetchrow(
        "SELECT ab.account_id, ab.status, ab.can_reply, a.owner_id, a.tg_user_id "
        "FROM account_business_bot ab JOIN tg_accounts a ON a.id = ab.account_id "
        "WHERE ab.connection_id=$1 ORDER BY ab.updated_at DESC LIMIT 1",
        str(connection_id))
    return dict(row) if row else None


async def is_account_contact(pool, account_id: int, user_id: int) -> bool:
    """Человек — в книге контактов аккаунта (по последней синхронизации)."""
    return bool(await pool.fetchval(
        "SELECT 1 FROM contact_sources cs JOIN unified_contacts uc ON uc.id = cs.contact_id "
        "WHERE cs.account_id=$1 AND uc.telegram_user_id=$2 "
        "AND COALESCE(cs.status, 'active')='active' LIMIT 1",
        int(account_id), int(user_id)))


async def on_business_message(pool, bot, message) -> bool:
    """business_message главному боту. True — подключение принадлежит аккаунту
    флота (Хранилищу его не отдавать), ответ, если нужен, поставлен задачей."""
    from services.logger import log_exc_swallow
    conn_id = getattr(message, "business_connection_id", None)
    try:
        acc = await business_account(pool, conn_id)
        if not acc and conn_id:
            # Апдейт business_connection бот мог пропустить: спросить подключение
            # у Telegram (для известного Хранилищу — один запрос к базе), и если
            # это аккаунт флота, note_connection запишет его здесь же.
            from services import vault_service
            if await vault_service.recover_connection(pool, bot, conn_id) is False:
                acc = await business_account(pool, conn_id)
    except Exception:
        log_exc_swallow(log, "account_sales: бизнес-подключение не прочитано")
        return False
    if not acc:
        return False
    try:
        account_id, owner_id = int(acc["account_id"]), int(acc["owner_id"])
        chat = getattr(message, "chat", None)
        chat_id = int(getattr(chat, "id", 0) or 0)
        sender = getattr(message, "from_user", None)
        sender_id = int(getattr(sender, "id", 0) or 0)
        if not chat_id or not sender_id or acc.get("status") != "connected":
            return True
        if getattr(message, "sender_business_bot", None) is not None:
            return True  # наш же ответ от имени аккаунта
        persona = await persona_for_account(pool, account_id)
        if not persona or int(persona.get("owner_id") or 0) != owner_id:
            return True
        if acc.get("tg_user_id") and sender_id == int(acc["tg_user_id"]):
            # Написал сам аккаунт, не через бота: владелец ответил клиенту сам.
            if not is_our_echo(account_id, chat_id) and chat_id not in SERVICE_USER_IDS:
                await _mark_human_took_over(pool, owner_id, account_id, chat_id)
            return True
        text = (getattr(message, "text", None) or "").strip()
        if not text:
            return True
        contact = (bool(persona.get("account_skip_contacts", True))
                   and await is_account_contact(pool, account_id, sender_id))
        ok, why = should_answer(
            persona, is_private=getattr(chat, "type", "private") == "private",
            is_group=False, chat_id=chat_id, chat_username=None, sender_id=sender_id,
            sender_username=getattr(sender, "username", None),
            sender_is_bot=bool(getattr(sender, "is_bot", False)),
            sender_is_contact=contact, sender_is_self=False, mentioned=False)
        if not ok:
            log.info("account_sales: acc=%s (бизнес-бот) молчит: %s", account_id, why)
            return True
        if not acc.get("can_reply"):
            log.warning("account_sales: acc=%s — у бизнес-бота нет права отвечать", account_id)
            from services import outcome_codes as oc
            await note_outcome(pool, owner_id, account_id, "error", oc.ERROR,
                               "Бизнес-боту не дано право отвечать — клиенту не ответили")
            return True
        _spawn(answer_business(pool, bot, owner_id, account_id, str(conn_id), chat_id,
                               sender, text))
        return True
    except Exception:
        log_exc_swallow(log, f"account_sales: бизнес-сообщение conn={conn_id}")
        return True


async def _forward_to_deal_topic(pool, bot, owner_id: int, account_id: int, customer: int,
                                 sender, text: str) -> None:
    """Сообщение клиента, пока диалог у человека, — в тему его сделки. Fail-soft."""
    from database import db
    from services import sales_desk
    try:
        uname = getattr(sender, "username", None)
        who = ("@" + uname) if uname else (_display_name(sender) or f"ID {customer}")
        msg = (f"💬 <b>Клиент пишет</b>\n👤 {html.escape(who)}\n\n" + html.escape(text[:700]) +
               "\n\n<i>Напишите ответ в этой теме: он уйдёт клиенту от имени аккаунта.</i>")
        # Ключ на каждое сообщение: без него второе сообщение клиента за минуту
        # съела бы защита уведомлений от повторов.
        await db.notify_if_enabled(pool, bot, int(owner_id), "leads", msg,
                                   dedup_key=f"acc_sales_msg:{account_id}:{customer}:{time.time_ns()}",
                                   project=sales_desk.deal_project(
                                       account_key(account_id), int(customer),
                                       f"{who} · аккаунт"))
    except Exception:
        log.warning("account_sales: сообщение клиента в тему не ушло acc=%s", account_id,
                    exc_info=True)


async def answer_business(pool, bot, owner_id: int, account_id: int, conn_id: str,
                          chat_id: int, sender, text: str) -> dict | None:
    """Ход менеджера и ответ через бизнес-бота от имени аккаунта."""
    from services import outcome_codes as oc
    from services.logger import log_exc_swallow
    customer = int(getattr(sender, "id", 0) or chat_id)
    lock = _locks.setdefault((int(account_id), int(chat_id)), asyncio.Lock())
    async with lock:
        try:
            if paused_for(account_id) > 0:
                await note_outcome(pool, owner_id, account_id, "error", oc.FLOOD_WAIT,
                                   "Пауза Telegram у аккаунта — клиенту не ответили")
                return None
            from services import infra_memory
            if await infra_memory.is_account_quarantined(pool, int(account_id)):
                log.info("account_sales: acc=%s в карантине — менеджер молчит", account_id)
                await note_outcome(pool, owner_id, account_id, "error", oc.DEFERRED,
                                   "Аккаунт отдыхает после ограничения — клиенту не ответили")
                return None
            persona = await persona_for_account(pool, account_id, fresh=True)
            if not persona or int(persona.get("owner_id") or 0) != int(owner_id):
                return None
            if hourly_left(account_id) <= 0:
                log.warning("account_sales: acc=%s — потолок %s ответов в час", account_id,
                            REPLIES_PER_HOUR)
                await note_outcome(pool, owner_id, account_id, "error", oc.DEFERRED,
                                   f"Потолок {REPLIES_PER_HOUR} ответов в час — клиенту не ответили")
                return None
            from services import bot_sales_persona as bsp
            res = await bsp.handle_incoming(
                pool, account_key(account_id), int(owner_id), customer, text,
                username=(getattr(sender, "username", None) or ""),
                name=_display_name(sender), persona=persona)
            if res and res.get("forward_to_staff"):
                # Диалог у человека: сообщение клиента — в тему его сделки, ответ
                # оттуда уйдёт клиенту от имени аккаунта (services/sales_desk).
                await _forward_to_deal_topic(pool, bot, owner_id, account_id, customer,
                                             sender, text)
            if not res or res.get("silent"):
                return res
            reply = res.get("reply") or ""
            if reply:
                failed: list[str] = []
                sent = await _deliver_business(bot, account_id, conn_id, chat_id, reply,
                                               failed=failed)
                if sent:
                    await _business_photos(pool, bot, owner_id, account_id, conn_id, chat_id,
                                           res.get("photos"))
                    await note_outcome(pool, owner_id, account_id, "ok", oc.OK)
                else:
                    why = failed[0] if failed else "пауза или потолок ответов"
                    await note_outcome(pool, owner_id, account_id, "error",
                                       oc.classify_message(why),
                                       f"Ответ клиенту не ушёл: {why}")
            await _after_turn(pool, bot, res, owner_id=owner_id, account_id=account_id,
                              customer=customer, sender=sender, text=text)
            return res
        except Exception as exc:
            log_exc_swallow(log, f"account_sales: бизнес-ответ acc={account_id} chat={chat_id}")
            await note_outcome(pool, owner_id, account_id, "error", oc.ERROR,
                               f"Ход менеджера сорвался: {type(exc).__name__}")

            async def _send(line: str) -> int:
                return await _deliver_business(bot, account_id, conn_id, chat_id, line)
            await _rescue(pool, bot, owner_id=owner_id, account_id=account_id,
                          customer=customer, sender=sender, text=text, send=_send)
            return None


async def _business_photos(pool, bot, owner_id: int, account_id: int, conn_id: str, chat_id: int,
                           photos) -> None:
    """Фото товаров после ответа через бизнес-бота (services/sales_photos). Fail-soft."""
    from services import sales_photos
    for ph in (photos or [])[:2]:
        try:
            photo = ph.get("url")
            if ph.get("product_id"):
                got = await sales_photos.load_upload(pool, ph["product_id"], owner_id)
                if not got:
                    continue
                from aiogram.types import BufferedInputFile
                photo = BufferedInputFile(got[1], filename="photo." + got[0].split("/")[-1])
            await asyncio.wait_for(bot.send_photo(
                chat_id=chat_id, photo=photo, business_connection_id=conn_id,
                caption=html.escape((ph.get("caption") or "")[:900])), timeout=SEND_TIMEOUT_S)
        except Exception:
            log.info("account_sales: фото товара не ушло acc=%s", account_id)


async def _deliver_business(bot, account_id: int, conn_id: str, chat_id: int, reply: str,
                            *, failed: list | None = None) -> int:
    """«Печатает…» → короткие реплики через бизнес-бота. Сколько ушло."""
    from services import bot_sales_persona as bsp
    sent = 0
    for chunk in bsp.split_reply(reply):
        if paused_for(account_id) > 0 or hourly_left(account_id) <= 0:
            break
        try:
            await bot.send_chat_action(chat_id=chat_id, action="typing",
                                       business_connection_id=conn_id)
        except Exception:
            log.debug("account_sales: «печатает» не ушло acc=%s", account_id)
        await asyncio.sleep(bsp.typing_delay(chunk))
        _mark_sending(account_id, chat_id)
        try:
            await asyncio.wait_for(
                bot.send_message(chat_id=chat_id, text=bsp.to_telegram_html(chunk),
                                 business_connection_id=conn_id),
                timeout=SEND_TIMEOUT_S)
        except Exception as exc:
            name = type(exc).__name__
            if failed is not None:
                failed.append(f"{name}: {exc}"[:200])
            retry = getattr(exc, "retry_after", None)
            if retry:
                _pause(account_id, float(retry))
                log.warning("account_sales: acc=%s бизнес-бот: пауза %ss", account_id, retry)
            else:
                log.info("account_sales: бизнес-ответ не ушёл acc=%s: %s", account_id, name)
            break
        _note_sent(account_id, chat_id)
        sent += 1
    return sent
