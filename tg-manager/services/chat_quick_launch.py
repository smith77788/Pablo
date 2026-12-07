"""Быстрый запуск операций из пульта в чате (bot/handlers/inline_panel.py).

Владелец сидит в нужном чате, набирает «@MEXAHI3MBOT @канал» или вставляет
ссылку на пост — и в пару нажатий ставит операцию на эту цель. Telegram не
сообщает боту, в каком чате набрана строка, поэтому цель называют явно:
юзернеймом, ссылкой t.me или выбором из своих каналов.

Здесь только сборка параметров и постановка через единственную дверь
`operation_bus.submit` (тариф, предохранители, идемпотентность двойного
нажатия — всё там). Параметры — ровно те, что ставят ветки бота
(bot/handlers/boost.py, bot/handlers/audience_parser.py), чтобы исполнитель
получил привычную форму. Аккаунты выбираются тем же запросом, что в накрутке
бота: живые, с сессией, не в кулдауне, сначала с большим доверием.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass

log = logging.getLogger(__name__)

_USER = r"[A-Za-z][A-Za-z0-9_]{3,31}"
_LINK = re.compile(rf"^(?:https?://)?(?:t\.me|telegram\.me)/(?:s/)?({_USER})(?:/(\d{{1,10}}))?/?(?:\?.*)?$", re.I)
_AT = re.compile(rf"^@({_USER})$")


@dataclass(frozen=True)
class Target:
    """Цель: публичный юзернейм ИЛИ чат по id (тот, где открыт пульт)."""
    username: str = ""
    post: int | None = None
    chat: int | None = None      # «голый» id канала/группы, без -100
    ref_override: str = ""       # ссылка, найденная для чата по id (юзернейм или инвайт)
    name: str = ""               # название чата, если известно

    @property
    def ref(self) -> str:
        if self.username:
            return "@" + self.username
        return self.ref_override

    @property
    def title(self) -> str:
        base = self.ref if self.username else (f"«{self.name}»" if self.name else "этот чат")
        return f"{base}, пост {self.post}" if self.post else base


def parse_target(text: str) -> Target | None:
    """Публичная цель из строки: @name, t.me/name или t.me/name/123."""
    raw = (text or "").strip()
    m = _AT.match(raw)
    if m:
        return Target(m.group(1))
    m = _LINK.match(raw)
    if m:
        post = int(m.group(2)) if m.group(2) else None
        if post is not None and not 1 <= post <= 2_147_483_647:
            post = None
        return Target(m.group(1), post)
    return None


def chat_from_inline_message_id(inline_message_id: str) -> int | None:
    """«Голый» id чата, в котором лежит сообщение, отправленное через inline.

    Telegram не говорит боту, в каком чате набрана строка, но идентификатор
    отправленного inline-сообщения — это упакованный InputBotInlineMessageID64
    (dc_id:int32, owner_id:int64, id:int32, access_hash:int64), и owner_id в
    нём — чат. У каналов и групп он отрицательный. Старый 20-байтный формат
    чата не содержит — тогда None, и пульт попросит назвать чат.
    """
    import base64
    import struct

    raw = (inline_message_id or "").strip()
    if not raw or len(raw) > 64:
        return None
    try:
        data = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
    except (ValueError, TypeError):
        return None
    if len(data) != 24:
        return None
    _dc, owner, _mid, _hash = struct.unpack("<iqiq", data)
    if owner >= 0:
        return None            # личный чат: действий «с этим чатом» нет
    bare = -owner
    text = str(bare)
    if text.startswith("100") and len(text) > 12:
        bare = int(text[3:])   # уже в виде -100…
    return bare or None


async def resolve_chat(bot, pool, owner_id: int, bare: int, post: int | None = None) -> Target | None:
    """Найти ссылку на чат по id: через сам Telegram (если бот в чате) или по своим каналам."""
    for chat_id in (int(f"-100{bare}"), -bare):
        try:
            chat = await bot.get_chat(chat_id)
        except Exception:
            continue
        ref = ("@" + chat.username) if chat.username else (chat.invite_link or "")
        return Target(username=chat.username or "", post=post, chat=bare,
                      ref_override="" if chat.username else ref, name=(chat.title or "")[:60])
    try:
        row = await pool.fetchrow(
            "SELECT username, title FROM managed_channels WHERE owner_id=$1 "
            "AND channel_id IN ($2, $3) ORDER BY added_at DESC LIMIT 1",
            owner_id, bare, int(f"-100{bare}"))
    except Exception:
        row = None
    if row and row["username"]:
        return Target(username=str(row["username"]).lstrip("@"), post=post, chat=bare,
                      name=str(row["title"] or "")[:60])
    if row:
        return Target(post=post, chat=bare, name=str(row["title"] or "")[:60])
    return Target(post=post, chat=bare)


@dataclass(frozen=True)
class QuickOp:
    code: str
    title: str
    op_type: str
    needs_post: bool = False
    uses_accounts: bool = True


# Код — две буквы: он едет в кнопке, а у кнопки 64 байта на всё.
QUICK_OPS: dict[str, QuickOp] = {
    "jn": QuickOp("jn", "➕ Вступить флотом", "bulk_join"),
    "lv": QuickOp("lv", "🚪 Покинуть флотом", "bulk_leave"),
    "vw": QuickOp("vw", "👁 Просмотры поста", "boost_views", needs_post=True),
    "rl": QuickOp("rl", "👍 Реакции на пост", "boost_reactions", needs_post=True),
    "rf": QuickOp("rf", "🔥 Реакции на пост", "boost_reactions", needs_post=True),
    "pa": QuickOp("pa", "🔎 Разбор участников", "parse_audience", uses_accounts=False),
}
_EMOJI = {"rl": "👍", "rf": "🔥"}

# Размеры: индекс едет в кнопке.
SIZES = (5, 20, 50)
LEAVE_SIZES = (5, 20, 500)
PARSE_LIMITS = (200, 1000, 5000)


def _sizes(op: QuickOp) -> tuple[int, ...]:
    return LEAVE_SIZES if op.code == "lv" else SIZES


def ops_for(target: Target) -> list[QuickOp]:
    return [op for op in QUICK_OPS.values() if target.post or not op.needs_post]


def size_label(op: QuickOp, idx: int) -> str:
    if op.code == "lv" and idx == len(LEAVE_SIZES) - 1:
        return "все аккаунты"
    if op.uses_accounts:
        return f"{_sizes(op)[idx]} акк."
    return f"до {PARSE_LIMITS[idx]}"


def describe(op: QuickOp, target: Target, idx: int) -> str:
    if op.code == "pa":
        return f"Разбор участников {target.title}: до {PARSE_LIMITS[idx]} человек, аккаунты выберет исполнитель."
    if op.code == "lv":
        who = "всеми аккаунтами флота" if idx == len(LEAVE_SIZES) - 1 else f"до {LEAVE_SIZES[idx]} аккаунтов"
        return f"Выход из {target.title} {who}: кто в чате не состоит, будет пропущен."
    if op.code == "jn":
        return (f"Вступление в {target.title}: до {SIZES[idx]} аккаунтов, с паузами и суточным лимитом "
                "вступлений каждого аккаунта.")
    what = {"vw": "просмотров", "rl": "реакций 👍", "rf": "реакций 🔥"}[op.code]
    return f"{target.title}: до {SIZES[idx]} {what} с ваших аккаунтов, по одному с аккаунта."


async def pick_accounts(pool, owner_id: int, count: int) -> list[int]:
    rows = await pool.fetch(
        "SELECT id FROM tg_accounts "
        "WHERE owner_id=$1 AND is_active=TRUE AND session_str IS NOT NULL "
        "AND (cooldown_until IS NULL OR cooldown_until < NOW()) "
        "ORDER BY trust_score DESC NULLS LAST LIMIT $2",
        owner_id, count,
    )
    return [int(r["id"]) for r in rows]


async def own_targets(pool, owner_id: int, limit: int = 12) -> list[Target]:
    """Свои публичные каналы и группы — цели, которые не надо набирать руками."""
    rows = await pool.fetch(
        "SELECT DISTINCT ON (lower(username)) username FROM managed_channels "
        "WHERE owner_id=$1 AND username IS NOT NULL AND username <> '' "
        "ORDER BY lower(username), added_at DESC LIMIT $2", owner_id, limit,
    )
    out = []
    for r in rows:
        t = parse_target("@" + str(r["username"]).lstrip("@"))
        if t:
            out.append(t)
    return out


async def launch(pool, owner_id: int, op: QuickOp, target: Target, idx: int) -> tuple[int | None, str]:
    """Поставить операцию. Возвращает (op_id или None, сообщение владельцу)."""
    from bot.utils.owner_error import owner_error
    from services import operation_bus
    from services.operation_bus import ImmunityBlockedError, PlanRequiredError

    if op.needs_post and not target.post:
        return None, "Для этого действия нужна ссылка на пост: t.me/канал/123."
    if not target.ref:
        return None, ("Не удалось узнать ссылку на этот чат. Добавьте бота в чат или назовите его "
                      "в строке: @MEXAHI3MBOT запуск @чат.")
    sizes = _sizes(op)
    idx = idx if 0 <= idx < len(sizes) else 0
    if op.uses_accounts:
        accounts = await pick_accounts(pool, owner_id, sizes[idx])
        if not accounts:
            return None, "Нет готовых аккаунтов: все в кулдауне, без сессии или выключены."
    else:
        accounts = []
    n = len(accounts)
    if op.code == "vw":
        params = {"channel": target.ref, "msg_ids": [target.post], "account_ids": accounts}
        total, label = n, f"Просмотры: {target.ref} × 1 сообщений × {n} акк."
    elif op.code in _EMOJI:
        emoji = _EMOJI[op.code]
        params = {"channel": target.ref, "msg_id": target.post, "emoji": emoji, "account_ids": accounts}
        total, label = n, f"Реакции {emoji}: {target.ref} × {n} акк."
    elif op.code == "jn":
        params = {"links": [target.ref], "account_ids": accounts, "delay_mode": "smart"}
        total, label = n, f"Вступление флотом: {target.ref} × {n} акк."
    elif op.code == "lv":
        params = {"channels": [target.ref], "account_ids": accounts, "proxy_mode": "bound"}
        total, label = n, f"Выход флотом: {target.ref} × {n} акк."
    else:
        limit = PARSE_LIMITS[idx]
        source = target.username or target.ref
        params = {"source_ref": source, "parse_type": "members", "limit": limit}
        total, label = limit, f"Разбор участников из {source} (до {limit})"
    try:
        op_id = await operation_bus.submit(pool, owner_id, op.op_type, params,
                                           total_items=total, label=label)
    except PlanRequiredError as exc:
        return None, f"Нужен тариф выше: {owner_error(exc)}"
    except ImmunityBlockedError as exc:
        return None, f"Сейчас этот тип операций приостановлен: {owner_error(exc)}"
    except Exception:
        log.exception("chat quick launch owner=%s op=%s", owner_id, op.op_type)
        return None, "Не удалось поставить операцию в очередь. Попробуйте через минуту."
    note = f"Операция #{op_id} поставлена в очередь."
    if op.uses_accounts and n < sizes[idx] and not (op.code == "lv" and idx == len(sizes) - 1):
        note += f" Готовых аккаунтов нашлось {n} из {sizes[idx]}."
    return op_id, note
