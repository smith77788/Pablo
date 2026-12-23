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
    _scope_cache[aid] = (now, p)
    return p


def forget_account(account_id: int) -> None:
    """Сбросить кэш персоны аккаунта (после назначения/снятия в этом процессе)."""
    _scope_cache.pop(int(account_id), None)


async def accounts_for_owner(pool, owner_id: int) -> list[dict]:
    """Аккаунты владельца, которым можно назначить менеджера: активные, с сессией."""
    rows = await pool.fetch(
        "SELECT id, phone, username, first_name, listener_enabled, listener_state, "
        "listener_reason, listener_state_at, listener_connected_at FROM tg_accounts "
        "WHERE owner_id=$1 AND is_active AND session_str IS NOT NULL "
        "AND btrim(session_str, CHR(9)||CHR(10)||CHR(13)||' ') <> '' "
        "AND COALESCE(acc_status, 'active')='active' ORDER BY id LIMIT 200",
        int(owner_id))
    from services.lead_desk import account_label
    return [{"id": int(r["id"]), "label": account_label(dict(r)),
             "listening": bool(r["listener_enabled"]), **_reception(dict(r))}
            for r in rows or ()]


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
        "  handed_off, handed_off_at, stage) "
        "VALUES ($1, $2, $3, (SELECT id FROM bot_sales_personas WHERE account_id=$4 "
        "  AND owner_id=$3 AND is_active LIMIT 1), TRUE, now(), 'handoff') "
        "ON CONFLICT (bot_id, customer_chat_id) DO UPDATE SET handed_off=TRUE, "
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


async def _after_turn(pool, bot, res: dict, *, owner_id: int, account_id: int,
                      customer: int, sender, text: str) -> None:
    """Владельцу — о передаче человеку и о подтверждённом заказе; заказ — в CRM.
    Отвечать клиенту владелец будет прямо с аккаунта, кнопки «ответить ботом»
    здесь не нужны."""
    from services.logger import log_exc_swallow
    if not (res.get("handoff") or (res.get("order_confirmed") and res.get("order_id"))):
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
            from services.sales_desk import AUTO_RETURN_HOURS
            msg = ("🙋 <b>Клиент просит живого человека</b>\n" + head +
                   f"\n<i>ID: {customer}</i>\n\n" + html.escape(text[:700]) +
                   "\n\n<i>Ответьте ему сами с этого аккаунта. Менеджер молчит в этом "
                   f"чате, пока вы ведёте разговор, и вернётся через {AUTO_RETURN_HOURS} ч "
                   "тишины.</i>")
            await db.notify_if_enabled(pool, bot, int(owner_id), "leads", msg,
                                       dedup_key=f"acc_sales_handoff:{account_id}:{customer}",
                                       project={"account_id": int(account_id)})
        if res.get("order_confirmed") and res.get("order_id"):
            msg = ("🛒 <b>Новый заказ</b>\n" + head + f"\n<i>ID: {customer}</i>\n\n" +
                   html.escape((res.get("order_summary") or "")[:1500]))
            await db.notify_if_enabled(pool, bot, int(owner_id), "leads", msg,
                                       dedup_key=f"acc_sales_order:{int(res['order_id'])}",
                                       project={"account_id": int(account_id)})
            from services import sales_desk
            await sales_desk.order_to_crm(pool, int(owner_id), int(res["order_id"]))
    except Exception:
        log_exc_swallow(log, f"account_sales: уведомление владельцу acc={account_id}")
