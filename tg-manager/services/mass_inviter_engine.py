"""Движок массового инвайтинга.

Поддерживает:
  - Добавление по user_id / @username
  - Добавление по номерам телефонов (import contact → invite → delete contact)

Обрабатывает:
  - UserPrivacyRestricted → пропустить
  - PeerFloodError → аккаунт перегрет, переключиться
  - UserNotMutualContact → только для закрытых групп, пропустить
  - FloodWaitError → пауза + flood_engine
  - UserAlreadyParticipant → считать как успех
"""

from __future__ import annotations

import asyncio
import logging
import os
import random
import re
from typing import Any
from services.invite_proof import InviteProof
from services.logger import log_exc_swallow

log = logging.getLogger(__name__)

_CONNECT_TIMEOUT = 15.0
_ACTION_TIMEOUT = 15.0
_BATCH_SIZE = 5  # Telegram разрешает добавлять до 5 за раз без флуда
# FloodWait длиннее этого (сек) — стоп-сигнал: продолжать инвайты во время
# активного длинного флуда = эскалация (Telegram усиливает ограничение). Короткий
# флуд пережидаем инлайн, длинный — прекращаем батч и сигналим наверх для cooldown.
_MAX_FLOOD_INLINE = 60

# Потолок размера списка на приём (защита от гигантских файлов/памяти). Раньше был
# жёсткий 500 — оператор просил принимать больше. Реальный темп/суточные лимиты
# инвайта всё равно ограничивает флот-логика; это лишь верхняя граница на приём.
MAX_INVITE_LIST = 200_000


# Кэш разрешённой сущности группы по (acc_id, group_ref) → (channel_id, access_hash).
# ЗАЧЕМ. Для приватной группы (t.me/+HASH) уже вступивший аккаунт разрешает её
# так: ImportChatInviteRequest → UserAlreadyParticipant → CheckChatInviteRequest.
# CheckChatInviteRequest жёстко флуд-лимитирован, а разрешение шло НА КАЖДЫЙ батч
# КАЖДЫМ аккаунтом — весь флот бил по нему десятки раз за прогон и ловил FloodWait
# (реальный лог: «A wait of 112s (CheckChatInviteRequest)»), из-за чего аккаунты
# не могли вступить/резолвить чат и инвайт валился. access_hash канала стабилен для
# аккаунта, поэтому разрешаем ОДИН раз на аккаунт за прогон и дальше строим
# InputPeerChannel из кэша — без сетевого резолва и без CheckChatInviteRequest.
_ENTITY_CACHE: dict = {}
_ENTITY_CACHE_MAX = 4000


def _entity_cache_key(acc_id, group_ref):
    if not acc_id:
        return None
    try:
        return (int(acc_id), str(group_ref))
    except (TypeError, ValueError):
        return None


def _cached_input_peer(acc_id, group_ref):
    key = _entity_cache_key(acc_id, group_ref)
    if not key:
        return None
    hit = _ENTITY_CACHE.get(key)
    if not hit:
        return None
    try:
        from telethon.tl.types import InputPeerChannel
        return InputPeerChannel(channel_id=hit[0], access_hash=hit[1])
    except Exception:
        return None


def _store_entity(acc_id, group_ref, entity) -> None:
    key = _entity_cache_key(acc_id, group_ref)
    if not key:
        return
    cid = getattr(entity, "id", None) or getattr(entity, "channel_id", None)
    ah = getattr(entity, "access_hash", None)
    if cid is None or ah is None:
        return
    try:
        cid, ah = int(cid), int(ah)
    except (TypeError, ValueError):
        return
    if len(_ENTITY_CACHE) >= _ENTITY_CACHE_MAX:
        _ENTITY_CACHE.clear()   # простой сброс при переполнении — кэш best-effort
    _ENTITY_CACHE[key] = (cid, ah)


def _as_channel_id(ref) -> int | None:
    """Числовой id канала из ссылки/строки: голый '2959208816' или маркированный
    '-1002959208816' → 2959208816. Иначе None. Username'ы Telegram не бывают
    из одних цифр, поэтому чисто числовая строка — всегда id канала, не @username.

    ЗАЧЕМ. При выборе ПРИВАТНОГО канала из своего списка (без @username) UI кладёт
    в поле голый channel_id. client.get_entity ПО СТРОКЕ трактует число как
    username и падает → «Группа недоступна ни одному аккаунту», хотя флот в чате.
    По этому id строим PeerChannel — аккаунт-участник знает его access_hash."""
    s = str(ref or "").strip()
    if not s:
        return None
    neg = s.startswith("-")
    digits = s[1:] if neg else s
    if not digits.isdigit():
        return None
    if neg:
        # Маркированная форма супергруппы/канала: -100XXXXXXXXXX → XXXXXXXXXX.
        if digits.startswith("100") and len(digits) > 3:
            return int(digits[3:])
        return None   # прочие отрицательные id (базовые группы) — не канал
    return int(digits)


def _coerce_user_ref(ref):
    """Числовой id пользователя, пришедший СТРОКОЙ, привести к int.

    ЗАЧЕМ. parse_user_refs отдаёт числовой id как строку ('123456789'), а
    client.get_entity ПО СТРОКЕ из одних цифр падает: username обязан начинаться
    с буквы, поэтому строка-число не проходит разбор username и уходит в
    «Cannot find any entity». По int Telethon хотя бы заглянет в кэш сессии и
    построит PeerUser — часть целей, недоступных как строка, так резолвится.
    @username, готовый int и прочее — возвращаем без изменений.
    """
    if isinstance(ref, str):
        s = ref.strip()
        if s.isdigit():
            try:
                return int(s)
            except (TypeError, ValueError):
                return ref
    return ref


def _group_channel_id(group):
    """id канала из разрешённой сущности.

    Обычная сущность канала несёт `.id`, а InputPeerChannel из кэша (кэш-хит
    отдаёт именно его) — `.channel_id` и БЕЗ `.id`. Без этого фолбэка
    channel_admin_status на кэш-хите возвращал бы channel_id=None, и «Выдать
    права инвайтерам» ложно рапортовал бы «нет промоутера», хотя аккаунт — админ.
    """
    return getattr(group, "id", None) or getattr(group, "channel_id", None)


async def _resolve_group_entity(client: Any, group_ref: str, acc_id=None) -> Any:
    """Resolve a group reference to an entity usable by InviteToChannelRequest.

    Handles both public (@username / t.me/username) and private invite-link
    (t.me/+HASH, t.me/joinchat/HASH) references. The naive `client.get_entity()`
    on a raw invite-link string either mismatches "joinchat" as a bogus username
    or fails outright for `+HASH` links — Telethon can't resolve an invite hash
    to a peer without ImportChatInviteRequest/CheckChatInviteRequest.

    acc_id — если задан, сущность кэшируется по (acc_id, group_ref): повторные
    батчи того же аккаунта берут её из кэша и НЕ дёргают флуд-лимитированный
    CheckChatInviteRequest (см. _ENTITY_CACHE).
    """
    cached = _cached_input_peer(acc_id, group_ref)
    if cached is not None:
        return cached

    # Числовой id канала (приватный канал, выбранный из своего списка без
    # @username) — резолвим через PeerChannel из кэша сессии аккаунта-участника.
    _chan_id = _as_channel_id(group_ref)
    if _chan_id is not None:
        from telethon.tl.types import PeerChannel
        try:
            ent = await asyncio.wait_for(
                client.get_entity(PeerChannel(_chan_id)), timeout=_ACTION_TIMEOUT
            )
        except asyncio.TimeoutError:
            raise
        except Exception:
            # Сессия из строки приходит с пустым кэшем сущностей: get_entity по
            # голому id не знает access_hash даже у аккаунта-участника. Раньше
            # на этом падали все проверки канала, выбранного из своего списка
            # без @username, — «система не видит ни одного аккаунта». Список
            # диалогов наполняет кэш, после чего канал находится по id.
            ent = None
            # Обход с потолком на шаг: голый iter_dialogs без него держал
            # инвайт-операцию на зависшем ответе сервера без конца.
            from services.dialog_walk import DialogWalk
            _walk = DialogWalk(client, where="inviter_resolve_channel",
                               step_timeout=_ACTION_TIMEOUT, limit=None)
            async for d in _walk:
                if int(getattr(d.entity, "id", 0) or 0) == int(_chan_id):
                    ent = d.entity
                    break
            if ent is None and _walk.error is not None:
                # Не «аккаунт не состоит в канале», а сбой обхода — пусть
                # разбирается как сбой (тайм-аут/сеть/мёртвая сессия).
                raise _walk.error
            if ent is None:
                raise ValueError("Канал не найден среди чатов аккаунта — "
                                 "аккаунт в нём не состоит")
        _store_entity(acc_id, group_ref, ent)
        return ent

    from services.account_manager import normalize_telegram_join_ref

    ref_kind, ref_value = normalize_telegram_join_ref(group_ref)
    if ref_kind != "invite":
        ent = await asyncio.wait_for(
            client.get_entity(ref_value or group_ref), timeout=_ACTION_TIMEOUT
        )
        _store_entity(acc_id, group_ref, ent)
        return ent

    from telethon.tl.functions.messages import (
        ImportChatInviteRequest,
        CheckChatInviteRequest,
    )
    from telethon.errors import UserAlreadyParticipantError

    try:
        _req = ImportChatInviteRequest(hash=ref_value)
        await _pace_turn(client, _req)
        result = await asyncio.wait_for(client(_req), timeout=_ACTION_TIMEOUT)
        chats = getattr(result, "chats", None) or []
        if chats:
            _store_entity(acc_id, group_ref, chats[0])
            return chats[0]
        raise ValueError("ImportChatInviteRequest returned no chat")
    except UserAlreadyParticipantError:
        # Account is already a member — peek instead of re-joining to get the entity.
        # Дорогой (флуд-лимитированный) путь: делаем его РЕДКИМ через кэш выше.
        info = await asyncio.wait_for(
            client(CheckChatInviteRequest(hash=ref_value)), timeout=_ACTION_TIMEOUT
        )
        chat = getattr(info, "chat", None)
        if chat is None:
            raise
        _store_entity(acc_id, group_ref, chat)
        return chat


# ── Добавление пачки user_id/username ────────────────────────────────────────

# ── Классификация отказов по цели ────────────────────────────────────────────
# Отказы инвайта делятся на горстку РАЗНЫХ по смыслу случаев, и оператору важно
# различать их: «приватность» — ограничение получателя (обходится только
# промоут-трюком; рассылку ссылок в ЛС незнакомцам здесь НЕ предлагаем — она
# собирает жалобы и убивает флот), «нет в Telegram» — мёртвая цель (убрать из базы), «в
# слишком многих чатах» — лимит на стороне цели (сегодня не добавится никак).
# Раньше всё, кроме приватности и флуда, сваливалось в «прочее»: крупнейшая по
# объёму корзина отказов не имела ни имени, ни смысла, и оператор не понимал,
# чинить ему аудиторию, права или аккаунты.
FAIL_PRIVACY = "privacy"          # настройки приватности получателя
FAIL_NOT_MUTUAL = "not_mutual"    # требует взаимного контакта
FAIL_DEAD = "dead"                # username не существует / аккаунт удалён
FAIL_TOO_MANY_CHATS = "too_many_chats"   # цель уже в предельном числе чатов
FAIL_BANNED = "banned_in_chat"    # цель забанена/кикнута в этом чате
FAIL_BLOCKED = "blocked"          # цель заблокировала инвайтера
FAIL_FLOOD = "flood"
FAIL_PERM = "perm"                # права/доступность самого чата
# Ниже — корзины, которых не было: всё это падало в «прочее» и пряталось от
# диагностики (на живом прогоне «прочее: 58» из 177 отказов).
FAIL_ALREADY_IN = "already_in"    # цель УЖЕ в чате — это не отказ вовсе
FAIL_CHAT_FULL = "chat_full"      # в чате предел участников
FAIL_RESTRICTED = "restricted"    # аккаунт цели ограничен Telegram
FAIL_IS_BOT = "is_bot"            # цель — бот, его так не добавить
# Бан/отзыв САМОГО аккаунта-инвайтера (не цели): Telegram цель даже не
# рассматривал. Такую «ошибку» нельзя вешать на цель — её нужно вернуть в
# очередь, а аккаунт вывести из круга и записать в пульс здоровья.
FAIL_SELF_BAN = "self_ban"
FAIL_OTHER = "other"

FAIL_LABELS = {
    FAIL_PRIVACY: "🔒 приватность (нельзя добавить)",
    FAIL_NOT_MUTUAL: "🔒 не в контактах",
    FAIL_DEAD: "👻 нет в Telegram (удалён/username свободен)",
    FAIL_TOO_MANY_CHATS: "📦 у цели предел по числу чатов",
    FAIL_BANNED: "⛔ цель забанена в этом чате",
    FAIL_BLOCKED: "🚷 цель заблокировала инвайтера",
    FAIL_FLOOD: "⏳ флуд-лимит",
    FAIL_PERM: "🚫 нет прав в чате",
    FAIL_ALREADY_IN: "✅ уже в чате",
    FAIL_CHAT_FULL: "📦 в чате предел участников",
    FAIL_RESTRICTED: "🚫 аккаунт цели ограничен Telegram",
    FAIL_IS_BOT: "🤖 цель — бот",
    FAIL_SELF_BAN: "🛑 инвайтер заблокирован/отозван (не вина цели)",
    FAIL_OTHER: "❓ прочее",
}

# Подсказка «что с этим делать» — по крупнейшей корзине отказов.
FAIL_ADVICE = {
    # Рассылку ссылок в ЛС незнакомцам здесь НЕ советуем: она собирает жалобы и
    # уничтожает флот (решение владельца). Приватность обходить нечем — честно
    # говорим об этом и предлагаем то, что не стоит аккаунтов.
    FAIL_PRIVACY: ("Приватность получателей Telegram обойти нельзя — ни одним "
                   "методом. Такие цели лучше исключить из базы: на них впустую "
                   "тратится дневной лимит аккаунтов. Приводить их стоит "
                   "публично — постом со ссылкой на чат, чтобы человек вступил сам."),
    FAIL_NOT_MUTUAL: ("Эти цели требуют взаимного контакта — добавить их нельзя. "
                      "Исключите их из базы, чтобы не жечь на них лимиты."),
    FAIL_DEAD: ("Аудитория устарела: этих аккаунтов больше нет. Соберите её заново "
                "и почистите базу — на мёртвых целях тратится дневной лимит."),
    FAIL_TOO_MANY_CHATS: ("Цели состоят в предельном числе чатов — Telegram не даст "
                          "добавить их никаким методом."),
    FAIL_BANNED: "Эти люди забанены в целевом чате — снимите бан или исключите их.",
    FAIL_BLOCKED: "Цели заблокировали ваши аккаунты — используйте другие инвайтеры.",
    FAIL_ALREADY_IN: ("Эти люди уже состоят в чате — это не отказ. Включите дедуп, "
                      "чтобы не тратить на них лимиты повторно."),
    FAIL_CHAT_FULL: ("В чате достигнут предел участников — Telegram больше никого "
                     "не пустит. Нужен новый чат."),
    FAIL_RESTRICTED: ("Аккаунты целей ограничены самим Telegram — добавить их нельзя, "
                      "исключите из базы."),
    FAIL_IS_BOT: "Ботов так не добавляют — их приглашает админ чата вручную.",
}

_DEAD_MARKERS = (
    "no user has", "cannot find any entity", "usernamenotoccupied",
    "usernameinvalid", "inputuserdeactivated", "userdeactivated",
    "peeridinvalid", "the username is not occupied",
)


def classify_invite_error(exc: BaseException) -> str:
    """К какой корзине отнести отказ по одной цели.

    Сначала по ИМЕНИ класса ошибки Telethon (устойчиво к формулировкам), затем по
    тексту — часть случаев Telethon отдаёт обычным ValueError без своего типа.
    """
    name = type(exc).__name__
    if name in ("UserPrivacyRestrictedError",):
        return FAIL_PRIVACY
    if name in ("UserNotMutualContactError",):
        return FAIL_NOT_MUTUAL
    if name in ("UserChannelsTooMuchError", "ChannelsTooMuchError"):
        return FAIL_TOO_MANY_CHATS
    # Бан/отзыв САМОГО инвайтера, а не цели. UserBannedInChannelError — «вы
    # забанены в этом канале» (про аккаунт, не про цель); остальные — сессия
    # мертва/отозвана/аккаунт деактивирован Telegram. Цель тут ни при чём —
    # возвращаем её в очередь, аккаунт выводим. Раньше это уходило в FAIL_BANNED/
    # FAIL_RESTRICTED (как вина цели) → цель списывалась и дедупилась навсегда.
    if name in ("UserBannedInChannelError", "UserDeactivatedBanError",
                "AuthKeyUnregisteredError", "AuthKeyDuplicatedError",
                "SessionRevokedError", "SessionExpiredError",
                "UserDeactivatedError"):
        return FAIL_SELF_BAN
    if name in ("UserKickedError",):
        return FAIL_BANNED
    if name in ("UserBlockedError", "YouBlockedUserError"):
        return FAIL_BLOCKED
    # Ниже — то, что раньше целиком падало в «прочее» и пряталось от диагностики.
    if name in ("UserAlreadyParticipantError",):
        return FAIL_ALREADY_IN
    if name in ("UsersTooMuchError", "ChatTooMuchError"):
        return FAIL_CHAT_FULL
    if name in ("UserRestrictedError",):
        return FAIL_RESTRICTED
    if name in ("BotGroupsBlockedError", "BotsTooMuchError"):
        return FAIL_IS_BOT
    if name in ("ChatAdminRequiredError", "ChatWriteForbiddenError",
                "ChannelPrivateError", "ChatIdInvalidError"):
        return FAIL_PERM
    if name in ("InputUserDeactivatedError", "UsernameNotOccupiedError",
                "UsernameInvalidError", "PeerIdInvalidError"):
        return FAIL_DEAD
    if "flood" in name.lower():
        return FAIL_FLOOD
    text = str(exc).lower()
    if any(m in text for m in _DEAD_MARKERS):
        return FAIL_DEAD
    if "too much" in text and "channel" in text:
        return FAIL_TOO_MANY_CHATS
    if "privacy" in text:
        return FAIL_PRIVACY
    # Текстовые варианты тех же случаев: Telethon часть из них отдаёт обычным
    # ValueError без своего типа, и они уходили в «прочее».
    if "already" in text and "participant" in text:
        return FAIL_ALREADY_IN
    if "too many members" in text or "users_too_much" in text \
            or "maximum number of users" in text:
        return FAIL_CHAT_FULL
    if "admin" in text and ("required" in text or "privileges" in text):
        return FAIL_PERM
    if "restricted" in text and "privacy" not in text:
        return FAIL_RESTRICTED
    if "bot" in text and ("can't" in text or "cannot" in text or "blocked" in text):
        return FAIL_IS_BOT
    return FAIL_OTHER


async def _pace_turn(client, request) -> None:
    """Очередь предохранителя темпа выжидается ДО таймаута действия: иначе
    интервал между инвайтами (20 с на «Обычном») съедал 15-секундный таймаут,
    вторая цель пачки падала «связь с Telegram оборвалась (TimeoutError)», и
    аккаунт приглашал по одному человеку (см. account_manager.pace_turn)."""
    from services import account_manager as _am
    await _am.pace_turn(client, request)


class _BatchTurn:
    """Батч — одно действие: интервал темпа выжидается перед ПЕРВЫМ запросом
    батча, остальные запросы того же батча идут сразу (pace_guard.batch_slot).

    Окно открывается только после того, как первый запрос ушёл: если
    предохранитель отказал (интервал длиннее, чем дверь ждёт на месте),
    отказ получает первый же запрос, и батч честно уходит в паузу, а не
    проскакивает интервал. Потолки часа и суток действуют и внутри батча."""

    def __init__(self, client):
        self._client = client
        self._first = True
        self._slot = None
        self.proof = InviteProof()

    async def before(self, request) -> None:
        if self._first:
            await _pace_turn(self._client, request)

    def after(self) -> None:
        if not self._first:
            return
        self._first = False
        from services import pace_guard as _pg
        self._slot = _pg.batch_slot(getattr(self._client, "_infragram_aid", None),
                                    "invite")
        self._slot.__enter__()

    def close(self) -> None:
        if self._slot is not None:
            self._slot.__exit__(None, None, None)
            self._slot = None


def _is_basic_chat(group) -> bool:
    """Обычный (не супер-) чат: туда Telegram добавляет только по одному."""
    return type(group).__name__ in ("Chat", "InputPeerChat", "ChatForbidden")


def _invite_request(group, user):
    """Запрос «добавить одного» под тип чата: канал/супергруппа или обычный чат."""
    if _is_basic_chat(group):
        from telethon.tl.functions.messages import AddChatUserRequest
        # 100 последних сообщений истории — как у клиентов Telegram.
        return AddChatUserRequest(chat_id=int(getattr(group, "chat_id", None)
                                              or getattr(group, "id")),
                                  user_id=user, fwd_limit=100)
    from telethon.tl.functions.channels import InviteToChannelRequest
    return InviteToChannelRequest(channel=group, users=[user])


def _log_link_lost(client, acc, action: str, exc: BaseException,
                   at: int, total: int) -> None:
    """Обрыв связи посреди батча — в лог с аккаунтом, прокси и местом.

    В отчёт операции идёт короткое «связь с Telegram оборвалась (TimeoutError)»;
    здесь — то, по чему видно, один это прокси или весь флот.
    """
    try:
        from services.account_manager import link_label, net_error_label
        log.warning("Связь с Telegram: %s — %s на цели %d из %d; цель и хвост "
                    "батча возвращены в очередь", link_label(client, acc, action),
                    net_error_label(exc), at + 1, total)
    except Exception:
        log.warning("invite: связь оборвалась (%s)", type(exc).__name__)


def is_link_failure(exc: BaseException) -> bool:
    """Сбой СВЯЗИ аккаунта с Telegram, а не отказ по цели.

    Тайм-аут ответа, обрыв соединения, отключённая сессия (`ConnectionError`
    Telethon), мёртвый прокси — всё это `OSError` (тайм-аут в 3.11+ тоже).
    Telegram цель не рассматривал, а следующая цель на том же соединении
    упадёт так же: раньше такой сбой считался отказом ЦЕЛИ («прочее»), цикл шёл
    дальше и за секунды списывал в ошибки весь остаток пачки, не возвращая его
    в очередь прогона.
    """
    return isinstance(exc, OSError)


# Порог: сколько РАЗНЫХ аккаунтов должны не суметь добавить никого в текущий
# чат (при нуле успехов в нём), чтобы счесть ограниченным сам ЧАТ, а не аккаунты.
CHAT_RESTRICTED_MIN_ACCOUNTS = 2


def chat_looks_restricted(blocked_accounts_since_success: int,
                          min_accounts: int = CHAT_RESTRICTED_MIN_ACCOUNTS) -> bool:
    """Чат получил ОГРАНИЧЕНИЕ Telegram (в него больше нельзя приглашать).

    Это видно не по одной цели, а по тому, что НЕСКОЛЬКО разных аккаунтов ПОДРЯД
    (без единого успеха между ними) не смогли добавить НИКОГО. Счётчик обнуляется
    при любом успехе в канале, поэтому срабатывает и когда чат ограничили ПОСЛЕ
    части приглашений (самый частый случай: инвайт шёл, затем Telegram прикрыл
    чат), а не только когда чат ограничен с самого начала.

    Один аккаунт мог не получить прав по своей причине; два и более подряд без
    единого успеха — это уже про чат, а не про аккаунты. Чистая функция, чтобы
    решение о переливе в резерв (дорогое: тратит резервный канал) можно было
    проверить без живого Telegram.
    """
    return blocked_accounts_since_success >= max(2, int(min_accounts))


# Пакетное добавление одним запросом: opt-in, по умолчанию ВЫКЛЮЧЕНО.
#
# Сейчас на каждую цель уходит два обращения к Telegram: get_entity + отдельный
# InviteToChannelRequest. Между тем конструктор принимает СПИСОК пользователей, а
# в ответе отдаёт missing_invitees — то есть поимённо сообщает, кого не добавил.
# Один запрос вместо N это и вдвое меньше вызовов (значит меньше поводов для
# PeerFlood), и более точная атрибуция, чем поштучный обход.
#
# Почему всё-таки за флагом. Проверить это можно только на живом Telegram, а
# путь — самый баноопасный в продукте. Плюс у пакета есть своя цена: ошибка,
# относящаяся к ОДНОЙ цели (удалённый аккаунт, приватность в старом слое),
# роняет весь запрос. Поэтому при такой ошибке мы автоматически откатываемся на
# поштучный путь для этого же батча — пакет не имеет права стоить целей.
#
# С 16.12.2026 пакет — путь по умолчанию (владелец: «батч — сколько людей
# приглашается за один раз, одной кнопкой, как в Telegram»). Поштучный путь
# остаётся откатом: INVITE_BULK_API=0, выключатель канарейки, предохранитель
# серии флудов, ошибка про одну цель и обычные чаты (там Telegram пачку не
# принимает). И в нём между людьми одного батча пауз нет.

# Ошибки, которые относятся к чату или аккаунту целиком: их пакет не «чинит»,
# и откатываться на поштучный путь бессмысленно — результат будет тот же.
_BULK_FATAL_NAMES = frozenset({
    "PeerFloodError", "FloodWaitError", "ChatAdminRequiredError",
    "ChatWriteForbiddenError", "ChannelPrivateError", "UsersTooMuchError",
})


# Крючок «пометь ДО действия». Необратимое действие (приглашение, промоут,
# ссылка в ЛС) помечается у вызывающего ПЕРЕД отправкой: обрыв процесса между
# действием и записью иначе зовёт человека второй раз, а это самый баноопасный
# путь продукта. Вызывающий сам решает, что делать с пометкой по ответу —
# движок лишь честно говорит «вот эти цели сейчас уходят в сеть».
async def _attempt(on_attempt, refs) -> None:
    """Сообщить вызывающему, что по этим целям сейчас будет действие."""
    if on_attempt is None:
        return
    try:
        await on_attempt([r for r in refs if r is not None])
    except Exception as _e:   # пометка не обязана ломать инвайт
        log.warning("invite: пометка перед действием не удалась (%s)", str(_e)[:80])


def _is_stop_error(exc: BaseException) -> bool:
    """Обрыв связи или бан самого инвайтера: дальше этим аккаунтом не идём."""
    return is_link_failure(exc) or classify_invite_error(exc) == FAIL_SELF_BAN


def _stop_flags(exc: BaseException) -> tuple[bool, str, str]:
    """(account_dead, причина, текст ошибки) для `_is_stop_error`."""
    _en = type(exc).__name__
    if classify_invite_error(exc) == FAIL_SELF_BAN:
        return True, ("session" if _en.startswith("AuthKey") or "Session" in _en
                      else "channel_ban" if _en == "UserBannedInChannelError"
                      else "banned"), f"account error: инвайтер заблокирован/отозван ({_en})"
    return False, "", f"account error: связь с Telegram оборвалась ({_en})"


async def _try_bulk_invite(client, group, user_refs: list, note,
                           on_attempt=None, *, resolved: list | None = None,
                           turn: "_BatchTurn | None" = None,
                           chunk: int | None = None) -> dict | None:
    """Одним запросом добавить весь батч. None — пакет не подошёл, нужен поштучный.

    Возвращает None ТОЛЬКО когда ошибка относится к одной цели: тогда вызывающий
    повторяет батч поштучно и не теряет остальных. Ошибки про чат или аккаунт
    (флуд, нет прав, чат закрыт) возвращаются как результат — поштучный обход дал
    бы ровно то же, только N запросами вместо одного.
    """
    from telethon.tl.functions.channels import InviteToChannelRequest

    _pre = resolved is not None
    resolved = list(resolved or [])
    errors: list[str] = []
    privacy_failed: list = []
    added: list = []     # реально добавленные — для дедупа у вызывающего
    dead: list = []      # перманентно мёртвые (username не существует)
    failed = 0
    for ref in ([] if _pre else user_refs):
        try:
            ent = await asyncio.wait_for(
                client.get_entity(_coerce_user_ref(ref)), timeout=_ACTION_TIMEOUT)
        except Exception as e:
            # Нерезолвящаяся цель — это её собственная беда, а не повод ломать
            # пакет: просто не кладём её в запрос.
            kind = classify_invite_error(e)
            note(kind)
            failed += 1
            if kind == FAIL_DEAD:
                dead.append(ref)
            errors.append(f"{ref}: {FAIL_LABELS.get(kind, str(e)[:80])}")
            continue
        resolved.append((ref, ent))

    if not resolved:
        return {"ok": 0, "failed": failed, "errors": errors,
                "privacy_failed": privacy_failed, "peer_flood": False,
                "flood_wait": 0, "no_rights": False, "untried": [],
                "added": added, "dead": dead,
                "short_floods": []}

    short_floods: list[int] = []
    # Флуд, нет прав, закрытый чат — отказ аккаунту или чату, а не целям: весь
    # пакет не тронут. Раньше его целиком писали в ошибки, исполнитель записывал
    # всех в дедуп и не возвращал в очередь — один флуд пакетом стоил пятерых.
    _untried = [r for r, _ in resolved]

    # Telegram принимает в одном запросе до сотни человек (столько добавляет за
    # раз и его клиент). Батч крупнее уходит кусками подряд, без пауз: для
    # владельца это по-прежнему одно нажатие.
    if chunk is None:
        from services import mass_rollout as _rollout
        chunk = _rollout.bulk_max_batch()
    chunk = max(1, int(chunk))
    _own_turn = turn is None
    turn = turn or _BatchTurn(client)
    _missing_raw: list = []
    _sent_ok: list = []   # куски, которые Telegram принял

    async def _send(part):
        _req = InviteToChannelRequest(channel=group, users=[e for _, e in part])
        await turn.before(_req)
        try:
            return await asyncio.wait_for(client(_req), timeout=_ACTION_TIMEOUT * 2)
        finally:
            turn.after()

    try:
        for _ci in range(0, len(resolved), chunk):
            part = resolved[_ci:_ci + chunk]
            # Не дошедшие куски — в очередь, если Telegram откажет аккаунту.
            _untried = [r for r, _ in resolved[_ci:]]
            try:
                # Один запрос на всех — значит в риске все разом.
                await _attempt(on_attempt, [r for r, _ in part])
                res = await _send(part)
            except Exception as first:
                # Короткий флуд поштучный путь просто пережидает и продолжает.
                # Пакет обязан вести себя так же: иначе 20-секундная пауза
                # вернулась бы как flood_wait, исполнитель отправил бы аккаунт
                # в cooldown и вывел из круга.
                if (type(first).__name__ == "FloodWaitError"
                        and not getattr(first, "infragram_pace_guard", False)
                        and int(getattr(first, "seconds", 0) or 0) <= _MAX_FLOOD_INLINE):
                    short_floods.append(int(getattr(first, "seconds", 0) or 0))
                    await asyncio.sleep(min(int(getattr(first, "seconds", 0) or 0), 60))
                    res = await _send(part)
                else:
                    if _sent_ok:
                        # Часть батча уже добавлена: откат на поштучный путь
                        # позвал бы их второй раз. Хвост — честно в очередь.
                        raise _PartialBulk(first) from first
                    raise
            _sent_ok.extend(part)
            turn.proof.accepted(part, res)
            _missing_raw.extend(list(getattr(res, "missing_invitees", None) or []))
    except _PartialBulk as pb:
        e = pb.cause
        _fw = int(getattr(e, "seconds", 0) or 0)
        _ok_part = _bulk_outcome(_sent_ok, _missing_raw, note)
        if _ok_part is None:
            _ok_part = {"ok": len(_sent_ok), "added": [r for r, _ in _sent_ok],
                        "privacy_failed": [], "errors": [], "failed": 0}
        _en = type(e).__name__
        if _own_turn:
            turn.close()
        if _is_stop_error(e):
            # Связь оборвалась или инвайтер забанен: принятые куски засчитаны,
            # хвост — в очередь другому аккаунту, поштучно этим не идём.
            return {"ok": _ok_part["ok"], "failed": failed + _ok_part["failed"],
                    "errors": errors + _ok_part["errors"],
                    "privacy_failed": privacy_failed + _ok_part["privacy_failed"],
                    "peer_flood": False, "flood_wait": 0, "no_rights": False,
                    "untried": _untried, "added": added + _ok_part["added"],
                    "dead": dead, "short_floods": short_floods, "stop": e}
        if _en not in _BULK_FATAL_NAMES:
            # Ошибка про одну цель в непервом куске: принятые куски засчитаны,
            # неотправленный хвост вызывающий добирает поштучно (без пауз).
            log.info("bulk invite: %s на куске — хвост поштучно", _en)
            return {"ok": _ok_part["ok"], "failed": failed + _ok_part["failed"],
                    "errors": errors + _ok_part["errors"],
                    "privacy_failed": privacy_failed + _ok_part["privacy_failed"],
                    "peer_flood": False, "flood_wait": 0, "no_rights": False,
                    "untried": [], "added": added + _ok_part["added"],
                    "dead": dead, "short_floods": short_floods,
                    "fallback": _untried}
        return {"ok": _ok_part["ok"], "failed": failed + _ok_part["failed"],
                "errors": errors + _ok_part["errors"] + [
                    f"account error: {_en} на части батча — остальные в очереди"],
                "privacy_failed": privacy_failed + _ok_part["privacy_failed"],
                "peer_flood": _en == "PeerFloodError",
                "flood_wait": _fw if _en == "FloodWaitError" else 0,
                "no_rights": _en in ("ChatAdminRequiredError", "ChatWriteForbiddenError"),
                "untried": _untried, "added": added + _ok_part["added"],
                "dead": dead, "short_floods": short_floods}
    except Exception as e:
        name = type(e).__name__
        if _own_turn:
            turn.close()
        if _is_stop_error(e):
            # Как в поштучном пути: обрыв связи и бан инвайтера — не отказ
            # целей. Весь батч — в очередь, по тому же аккаунту дальше не идём.
            return {"ok": 0, "failed": failed, "errors": errors,
                    "privacy_failed": privacy_failed, "peer_flood": False,
                    "flood_wait": 0, "no_rights": False, "untried": _untried,
                    "added": [], "dead": dead, "short_floods": short_floods,
                    "stop": e}
        if name not in _BULK_FATAL_NAMES:
            # Ошибка относится к одной из целей — откатываемся на поштучный путь.
            log.info("bulk invite: %s — откат на поштучный путь", name)
            return None
        if name == "PeerFloodError":
            return {"ok": 0, "failed": failed, "errors":
                    errors + ["account error: peer flood — аккаунт ограничен"],
                    "privacy_failed": privacy_failed, "peer_flood": True,
                    "flood_wait": 0, "no_rights": False, "untried": _untried,
 "added": [], "dead": dead,
                    "short_floods": short_floods}
        if name == "FloodWaitError":
            _fw = int(getattr(e, "seconds", 60) or 60)
            return {"ok": 0, "failed": failed,
                    "errors": errors + [f"account error: flood wait {_fw}s"],
                    "privacy_failed": privacy_failed, "peer_flood": False,
                    "flood_wait": _fw, "no_rights": False, "untried": _untried,
 "added": [], "dead": dead,
                    "short_floods": short_floods}
        if name in ("ChatAdminRequiredError", "ChatWriteForbiddenError"):
            # Оба — про права ЭТОГО аккаунта (см. поштучный путь invite_batch).
            return {"ok": 0, "failed": failed, "errors": errors + [
                "account error: у аккаунта нет прав добавлять участников"],
                "privacy_failed": privacy_failed, "peer_flood": False,
                "flood_wait": 0, "no_rights": True, "untried": _untried,
 "added": [], "dead": dead,
                "short_floods": short_floods}
        return {"ok": 0, "failed": failed,
                "errors": errors + [f"group error: {name}"],
                "privacy_failed": privacy_failed, "peer_flood": False,
                "flood_wait": 0, "no_rights": False, "untried": _untried,
 "added": [], "dead": dead,
                "short_floods": short_floods}

    if _own_turn:
        turn.close()
    out = _bulk_outcome(resolved, _missing_raw, note)
    if out is None:
        return None
    return {"ok": out["ok"], "failed": failed + out["failed"],
            "errors": errors + out["errors"],
            "privacy_failed": privacy_failed + out["privacy_failed"],
            "peer_flood": False, "flood_wait": 0, "no_rights": False, "untried": [],
            "added": added + out["added"], "dead": dead,
            "short_floods": short_floods}


class _PartialBulk(Exception):
    """Отказ Telegram на куске батча, когда предыдущие куски уже добавлены."""

    def __init__(self, cause: BaseException):
        super().__init__(str(cause))
        self.cause = cause


def _bulk_outcome(resolved: list, _raw_missing: list, note) -> dict | None:
    """Исход пакета по каждой цели из missing_invitees. None — ответ не
    сопоставить с целями (тогда безопаснее поштучный путь)."""
    errors: list[str] = []
    privacy_failed: list = []
    added: list = []
    failed = 0
    # Кого Telegram не добавил — говорит поимённо. Это ТОЧНЕЕ поштучного обхода:
    # там «не добавлен» приходилось выводить из отсутствия исключения.
    missing = set()
    for m in _raw_missing:
        # user_id — форма Telethon; на всякий случай принимаем и вложенного user.
        uid = getattr(m, "user_id", None)
        if uid is None:
            uid = getattr(getattr(m, "user", None), "id", None)
        if uid is not None:
            missing.add(int(uid))
    if _raw_missing and not missing:
        # Telegram сказал, что добавил не всех, но сопоставить их с целями не
        # вышло (незнакомая форма ответа). Засчитать успех всем — худшее, что
        # можно сделать: отчёт соврёт, дневной бюджет уйдёт на фантомов, а
        # промоут-трюк не получит тех, кого мог бы добрать. Откатываемся на
        # поштучный путь: он определяет исход по каждой цели сам.
        log.warning("bulk invite: %d missing_invitees не сопоставлены — "
                    "откат на поштучный путь", len(_raw_missing))
        return None
    ok = 0
    for ref, ent in resolved:
        if int(getattr(ent, "id", 0) or 0) in missing:
            failed += 1
            note(FAIL_PRIVACY)
            privacy_failed.append(ref)
            errors.append(f"{ref}: not added (privacy/limit — missing_invitee)")
        else:
            ok += 1
            added.append(ref)
    return {"ok": ok, "failed": failed, "errors": errors,
            "privacy_failed": privacy_failed, "added": added}


async def invite_batch(
    session_string: str,
    _acc: dict | None,
    group_ref: str,
    user_refs: list[str | int],
    pace_mult: float = 1.0,
    bulk: bool | None = None,
    *,
    bulk_breaker_bypass: bool = False,
    on_attempt=None,
) -> dict[str, Any]:
    """Добавить список пользователей (ID или @username) в группу.

    Батч — одно нажатие, как в клиенте Telegram (владелец, 16.12.2026): весь
    список уходит одним InviteToChannelRequest (до `bulk_max_batch()` человек
    в запросе, крупнее — кусками подряд). Поштучный путь — откат (ошибка про
    одну цель, обычный чат, выключатель) и тоже без пауз между людьми.
    Интервал предохранителя темпа выжидается только перед первым запросом
    батча (`_BatchTurn`); паузы между батчами держит исполнитель.

    pace_mult — оставлен ради совместимости вызова: пауз внутри батча нет.

    Возвращает:
      {"ok", "already_in", "unproven", "failed", "peer_flood", "flood_wait", "errors",
       "privacy_failed", "no_rights", "fail_kinds"} — fail_kinds это {корзина: счётчик}, чтобы
      вызывающему не приходилось угадывать причину разбором английского текста.
    """
    from services.account_manager import connect_client
    from telethon.tl.functions.channels import InviteToChannelRequest
    from telethon.errors import (
        UserPrivacyRestrictedError,
        UserAlreadyParticipantError,
        PeerFloodError,
        UserNotMutualContactError,
        FloodWaitError,
        ChatWriteForbiddenError,
        ChannelPrivateError,
        ChatAdminRequiredError,
    )
    try:
        from telethon.errors import UsersTooMuchError
    except Exception:  # имя может отличаться между версиями telethon
        UsersTooMuchError = ()

    client = None
    ok, failed = 0, 0
    errors: list[str] = []
    peer_flood = False
    flood_wait = 0
    no_rights = False  # у ЭТОГО аккаунта нет прав админа (проблема аккаунта, не группы)
    # Бан/отзыв САМОГО инвайтера: цель(и) не виноваты, их Telegram не рассматривал.
    # Вызывающий выводит аккаунт из круга, пишет в пульс здоровья, а цели (они в
    # untried) возвращает в очередь — НЕ в провал и НЕ в дедуп.
    account_dead = False
    account_dead_reason = ""     # "banned" | "session" | "channel_ban"
    fail_kinds: dict[str, int] = {}
    # Исход ПО КАЖДОЙ цели — чтобы вызывающий дедупил только РЕАЛЬНО решённых
    # (добавлен / уже в чате / мёртвый username), а временные сбои (флуд, таймаут,
    # «прочее») не писал в журнал приглашённых: иначе человек, на котором один раз
    # моргнула сеть, больше НИКОГДА не приглашался (жалоба владельца).
    added_refs: list = []        # реально добавлены или уже в чате (для дедупа)
    dead_refs: list = []         # username не существует / аккаунт удалён (перманентно)
    unproven = 0                 # приняты Telegram, но вступление не проверено (часть ok)
    already_in = 0               # уже были в чате — не новый инвайт, в ok не считаем

    def _note(kind: str) -> None:
        fail_kinds[kind] = fail_kinds.get(kind, 0) + 1
    # Цели, которые отклонены приватностью/не-взаимностью — их прямой инвайт не
    # берёт, но может взять «добавление через выдачу админки» (промоут-трюк).
    privacy_failed: list = []
    # Цели, до которых дело не дошло (флуд аккаунта, закрытый чат, нет прав,
    # обрыв связи): их Telegram не добавлял и не отклонял. Исполнитель вернёт их
    # в очередь и НЕ запишет в дедуп. Срез с этого индекса.
    untried_from = len(user_refs)
    _cur = 0
    # Короткие паузы Telegram, пережитые на месте: исполнитель записывает их в
    # пульс аккаунта (flood_engine), иначе темп аккаунта не учится на них.
    short_floods: list[int] = []

    _turn = None
    try:
        client = await connect_client(session_string, _acc, "invite")
        group = await _resolve_group_entity(client, group_ref, acc_id=(_acc or {}).get("id"))
        # Батч — одно действие: интервал темпа только перед первым запросом.
        _turn = _BatchTurn(client)

        from services import mass_rollout as _rollout
        from services import metrics as _metrics
        _use_bulk = (not _rollout.bulk_env_off()) if bulk is None else bool(bulk)
        if _use_bulk and len(user_refs) > 1:
            # Сработавший предохранитель и обычный чат (там Telegram добавляет
            # только по одному) идут поштучно — цели не теряются, и пауз между
            # людьми батча нет и там. Крупный батч НЕ режется: он уходит кусками
            # по `bulk_max_batch()` подряд (см. _try_bulk_invite).
            if _rollout.bulk_breaker_open() and not bulk_breaker_bypass:
                # Авто-предохранитель — это защита ПО УМОЛЧАНИЮ. Когда владелец
                # ЯВНО задал размер батча (экран инвайта), это его осознанный
                # выбор «добавлять пакетом, как в клиенте Telegram», и авто-откат
                # на поштучный путь его молча не отменяет (жалоба 16.12.2026:
                # «указал батч, а приглашает по одному»). Жёсткие гейты — kill-
                # выключатель (выше, в вызывающем) и обычный чат (ниже) — остаются,
                # и живые флуды всё так же тормозят аккаунт поимённо.
                _use_bulk = False
                _metrics.inc("infragram_invite_bulk_skipped_total", {"reason": "breaker"})
            elif _is_basic_chat(group):
                _use_bulk = False
                _metrics.inc("infragram_invite_bulk_skipped_total", {"reason": "basic_chat"})
        if _use_bulk and len(user_refs) > 1:
            _bulk = await _try_bulk_invite(client, group, user_refs, _note,
                                           on_attempt=on_attempt, turn=_turn,
                                           chunk=_rollout.bulk_max_batch())
            _rollout.record_bulk_batch(
                "fallback" if _bulk is None or _bulk.get("fallback")
                else "peer_flood" if _bulk.get("peer_flood")
                else "flood_wait" if _bulk.get("flood_wait")
                else "fatal" if _bulk.get("no_rights")
                else "ok")
            if _bulk is not None and _bulk.get("fallback"):
                # Часть батча принята пакетом; хвост после ошибки про одну цель
                # добираем поштучно ниже — в том же батче, без пауз.
                ok += _bulk["ok"]
                failed += _bulk["failed"]
                errors.extend(_bulk["errors"])
                privacy_failed.extend(_bulk["privacy_failed"])
                added_refs.extend(_bulk.get("added") or [])
                dead_refs.extend(_bulk.get("dead") or [])
                short_floods.extend(_bulk.get("short_floods") or [])
                user_refs = list(_bulk["fallback"])
                untried_from = len(user_refs)
            elif _bulk is not None:
                ok += _bulk["ok"]
                failed += _bulk["failed"]
                errors.extend(_bulk["errors"])
                privacy_failed.extend(_bulk["privacy_failed"])
                if _bulk.get("stop") is not None:
                    account_dead, account_dead_reason, _msg = _stop_flags(_bulk["stop"])
                    if not account_dead:
                        _log_link_lost(client, _acc, "invite", _bulk["stop"], 0,
                                       len(user_refs))
                    errors.append(_msg)
                # Паузу между батчами держат исполнитель и предохранитель темпа;
                # своя пауза движка после батча только задерживала итог.
                return await _turn.proof.settle(client, group, {
                        "ok": ok, "failed": failed, "peer_flood": _bulk["peer_flood"],
                        "flood_wait": _bulk["flood_wait"], "errors": errors,
                        "privacy_failed": privacy_failed,
                        "no_rights": _bulk["no_rights"], "fail_kinds": fail_kinds,
                        "account_dead": account_dead,
                        "account_dead_reason": account_dead_reason,
                        "added": list(_bulk.get("added") or []),
                        "dead": list(_bulk.get("dead") or []),
                        "already_in": 0,
                        "untried": list(_bulk.get("untried") or []),
                        "short_floods": list(_bulk.get("short_floods") or []),
                        "bulk": True})
            # None — пакет не подошёл (ошибка про одну цель): идём поштучно ниже,
            # НЕ теряя целей. Счётчики пакета при этом не применялись.

        _i = 0
        _flood_retried = False
        while _i < len(user_refs):
            ref = user_refs[_i]
            _cur = _i
            try:
                user = await asyncio.wait_for(
                    client.get_entity(_coerce_user_ref(ref)), timeout=_ACTION_TIMEOUT)
                await _attempt(on_attempt, [ref])
                _req = _invite_request(group, user)
                await _turn.before(_req)
                try:
                    _res = await asyncio.wait_for(client(_req), timeout=_ACTION_TIMEOUT)
                finally:
                    _turn.after()
                # ЧЕСТНЫЙ УСПЕХ: в современных слоях Telegram НЕ бросает
                # UserPrivacyRestricted, а тихо возвращает пользователя в
                # missing_invitees (не добавлен: приватность/премиум/лимит). Считать
                # такой ответ успехом = врать в отчёте И тратить дневной бюджет
                # аккаунта на фантомы. Не добавлен → в privacy_failed (как и явную
                # privacy-ошибку — уйдёт в промоут/контакт-фолбэк).
                if getattr(_res, "missing_invitees", None):
                    failed += 1
                    _note(FAIL_PRIVACY)
                    privacy_failed.append(ref)
                    errors.append(f"{ref}: not added (privacy/limit — missing_invitee)")
                else:
                    ok += 1
                    added_refs.append(ref)
                    _turn.proof.accepted([(ref, user)], _res)
                # Пауз между людьми одного батча нет: батч — одно нажатие
                # (владелец, 16.12.2026). Темп держится паузой между батчами.
            except UserAlreadyParticipantError:
                # УЖЕ в чате — это не новый инвайт: добавления не было, дневной
                # лимит аккаунта на инвайты тратить на него нельзя, и в «приглашено
                # N» он врёт (жалоба владельца: счётчик завышен). Считаем отдельной
                # корзиной already_in; дедупим (повторять незачем), но в ok/invites
                # НЕ кладём.
                already_in += 1
                added_refs.append(ref)
            except UserPrivacyRestrictedError:
                failed += 1
                _note(FAIL_PRIVACY)
                privacy_failed.append(ref)
                errors.append(f"{ref}: privacy restricted")
            except UserNotMutualContactError:
                failed += 1
                _note(FAIL_NOT_MUTUAL)
                privacy_failed.append(ref)
                errors.append(f"{ref}: not mutual contact")
            except PeerFloodError:
                # Флуд — отказ АККАУНТУ, а не цели: Telegram её не добавлял и не
                # отклонял. Раньше цель шла в «ошибки», попадала в дедуп как
                # обработанная и не возвращалась в очередь — каждый флуд молча
                # стоил одного человека из аудитории. Теперь она в untried.
                peer_flood = True
                untried_from = _cur
                errors.append("account error: peer flood — аккаунт ограничен")
                break  # аккаунт перегрет, дальше не пробуем
            except FloodWaitError as e:
                _fw = int(getattr(e, "seconds", 60) or 60)
                if _fw > _MAX_FLOOD_INLINE:
                    # Длинный флуд: НЕ инвайтим во время активного флуда (эскалация).
                    flood_wait = _fw
                    untried_from = _cur
                    errors.append(f"account error: flood wait {_fw}s")
                    break
                # Короткую паузу пережидаем и повторяем ЭТУ ЖЕ цель (один раз):
                # раньше цикл шёл дальше, и цель, на которой пришла пауза,
                # списывалась в ошибки, хотя её никто не отклонял.
                short_floods.append(_fw)
                await asyncio.sleep(min(_fw, 60))
                if not _flood_retried:
                    _flood_retried = True
                    continue
                failed += 1
                _note(FAIL_FLOOD)
                errors.append(f"{ref}: flood wait {_fw}s")
            except ChatAdminRequiredError:
                # Не про пользователя и НЕ про группу — про ПРАВА ЭТОГО аккаунта.
                # Для канала добавлять участников может только админ с правом
                # «Добавлять подписчиков». Раньше это метилось «group error» и
                # ВАЛИЛО всю операцию, хотя у ДРУГИХ аккаунтов (создатель) права
                # есть. Теперь помечаем no_rights → вызывающий выводит ЭТОТ аккаунт
                # из круга и продолжает аккаунтами с правами, а не рушит прогон.
                no_rights = True
                untried_from = _cur
                errors.append("account error: у аккаунта нет прав добавлять участников "
                              "(не админ / права ещё не применились)")
                break
            except ChatWriteForbiddenError:
                # Тоже про ПРАВА ЭТОГО аккаунта, а не про чат. Так Telegram
                # отвечает на InviteToChannel в канале аккаунту, который в нём
                # не админ (или ещё не участник): ровно состояние инвайтера ДО
                # выдачи ему админки. Раньше это шло «group error» — первый же
                # инвайтер без прав объявлял весь канал закрытым, прогон вставал
                # с ошибкой, а выдача прав «на лету» (ветка no_rights у
                # исполнителя) так и не запускалась. Если чат закрыт по-настоящему,
                # его поймает тот же детектор, что и для ChatAdminRequired:
                # несколько аккаунтов без единого успеха (chat_looks_restricted).
                no_rights = True
                untried_from = _cur
                errors.append("account error: аккаунт не может приглашать в этот чат "
                              "(не админ / не участник / права ещё не применились)")
                break
            except UsersTooMuchError:
                # Беда чата, а не цели: она возвращается в очередь (её возьмёт
                # следующая дочерняя группа, если включена ротация).
                untried_from = _cur
                errors.append("group error: в чате достигнут лимит участников Telegram")
                break
            except ChannelPrivateError as e:
                untried_from = _cur
                errors.append(f"group error: нет доступа к чату ({type(e).__name__})")
                break  # группа закрыта/удалена
            except OSError as e:
                # Связь, а не цель (см. is_link_failure): текущая и хвост — в
                # очередь прогона, аккаунт попробует снова со свежим подключением.
                untried_from = _cur
                _log_link_lost(client, _acc, "invite", e, _cur, len(user_refs))
                errors.append(f"account error: связь с Telegram оборвалась "
                              f"({type(e).__name__})")
                break
            except Exception as e:
                # Сюда попадает большинство реальных отказов: мёртвый username,
                # удалённый аккаунт, «слишком много чатов», бан в чате. Раньше
                # все они уходили в отчёт сырым английским текстом Telethon и
                # считались одной корзиной «прочее».
                _kind = classify_invite_error(e)
                if _kind == FAIL_SELF_BAN:
                    # Забанен/отозван САМ инвайтер — не вина цели: Telegram её
                    # даже не рассматривал. Цель (и хвост) возвращаются в очередь
                    # (untried), аккаунт выводится из круга и пишется в пульс
                    # здоровья. Раньше это ловилось как FAIL_RESTRICTED/FAIL_BANNED
                    # → цель списывалась в провал и в дедуп, и человек больше
                    # никогда не дозывался.
                    account_dead = True
                    _en = type(e).__name__
                    account_dead_reason = (
                        "session" if _en.startswith("AuthKey") or "Session" in _en
                        else "channel_ban" if _en == "UserBannedInChannelError"
                        else "banned")
                    untried_from = _cur
                    errors.append(
                        f"account error: инвайтер заблокирован/отозван ({_en})")
                    break
                _note(_kind)
                failed += 1
                if _kind in (FAIL_PRIVACY, FAIL_NOT_MUTUAL):
                    privacy_failed.append(ref)
                if _kind == FAIL_DEAD:
                    dead_refs.append(ref)  # перманентно мёртвый — дедупим
                errors.append(f"{ref}: {FAIL_LABELS.get(_kind, str(e)[:80])}")
                if _kind == FAIL_OTHER:
                    log.warning("invite failed: %s", e)
            _i += 1
            _flood_retried = False

    except Exception as exc:
        untried_from = min(untried_from, _cur)
        # Флуд во время резолва группы (приват-ссылка → CheckChatInviteRequest,
        # числовой id → get_entity) раньше уходил сюда как «connect»-ошибка с
        # flood_wait=0. Исполнитель не видел флуд-сигнала, ретайрил аккаунт как
        # «не смог подключиться» и НЕ считал флуд в стоп-кран флота — весь флот
        # выжигался на резолве по одному, а стоп так и не срабатывал. Пробрасываем
        # флуд наружу, чтобы стоп-кран и cooldown отработали как на инвайте.
        _en = type(exc).__name__
        if _en == "PeerFloodError":
            peer_flood = True
            _note(FAIL_FLOOD)
        elif _en == "FloodWaitError":
            flood_wait = int(getattr(exc, "seconds", 0) or 0)
            _note(FAIL_FLOOD)
        elif classify_invite_error(exc) == FAIL_SELF_BAN:
            # Сессия отозвана/аккаунт забанен уже на подключении — не вина целей:
            # весь батч возвращается в очередь, аккаунт выводится из круга.
            account_dead = True
            account_dead_reason = (
                "session" if _en.startswith("AuthKey") or "Session" in _en
                else "banned")
        log.warning("invite_batch connect/group error: %s", exc)
        errors.append(f"connect: {str(exc)[:100]}")
    else:
        if ok:
            _settled = await _turn.proof.settle(client, group, {
                "ok": ok, "already_in": already_in, "untried": user_refs[untried_from:]})
            ok, already_in, unproven = (_settled[k] for k in ("ok", "already_in", "unproven"))
    finally:
        if _turn is not None:
            _turn.close()
        # client остаётся None, если упал сам connect_client — тогда disconnect
        # звать не на чем, и попытка давала лишний AttributeError в логе поверх
        # настоящей причины сбоя.
        if client is not None:
            try:
                await _safe_disconnect(client)
            except Exception:
                log_exc_swallow(log, "invite_batch: disconnect")

    return {"ok": ok, "failed": failed, "peer_flood": peer_flood,
            "flood_wait": flood_wait, "errors": errors,
            "privacy_failed": privacy_failed, "no_rights": no_rights,
            "account_dead": account_dead, "account_dead_reason": account_dead_reason,
            "added": added_refs, "dead": dead_refs, "already_in": already_in, "unproven": unproven,
            "fail_kinds": fail_kinds,
            "untried": list(user_refs[untried_from:]),
            "short_floods": short_floods}


# ── Автовыдача прав админа инвайтерам + «промоут-трюк» ───────────────────────

async def channel_admin_status(session_string: str, _acc: dict | None,
                               group_ref: str) -> dict[str, Any]:
    """Права ЭТОГО аккаунта в целевом чате: создатель / админ с add_admins / инвайт.

    Нужно, чтобы выбрать «промоутера» — аккаунт, который вправе выдавать админку
    остальным инвайтерам (и добавлять через промоут-трюк). Только чтение.
    """
    from services.account_manager import connect_client
    from telethon.tl.functions.channels import GetParticipantRequest
    from telethon.tl.types import ChannelParticipantCreator, ChannelParticipantAdmin

    client = None
    try:
        client = await connect_client(session_string, _acc, "invite")
        group = await _resolve_group_entity(client, group_ref, acc_id=(_acc or {}).get("id"))
        me = await asyncio.wait_for(client.get_me(), timeout=_ACTION_TIMEOUT)
        _chan_id = _group_channel_id(group)  # id чата — чтобы вызвать promote_all_admins
        # Реальное число участников канала. Нужно для ротации резерва ПО ФАКТУ
        # (а не по числу отправленных инвайтов): если часть приглашённых вышла,
        # дозабиваем канал, а не ротируем рано. Читаем из резолвнутого entity,
        # иначе одним GetFullChannel. Сбой чтения → -1 (неизвестно), не блокирует.
        _members = getattr(group, "participants_count", None)
        if _members is None:
            try:
                from telethon.tl.functions.channels import GetFullChannelRequest
                _full = await asyncio.wait_for(
                    client(GetFullChannelRequest(group)), timeout=_ACTION_TIMEOUT)
                _members = getattr(_full.full_chat, "participants_count", None)
            except Exception:
                _members = None
        _members = int(_members) if _members is not None else -1
        part = await asyncio.wait_for(
            client(GetParticipantRequest(channel=group, participant="me")),
            timeout=_ACTION_TIMEOUT)
        p = part.participant
        if isinstance(p, ChannelParticipantCreator):
            return {"ok": True, "user_id": me.id, "creator": True,
                    "can_promote": True, "can_invite": True, "channel_id": _chan_id,
                    "participants": _members}
        if isinstance(p, ChannelParticipantAdmin):
            r = getattr(p, "admin_rights", None)
            return {"ok": True, "user_id": me.id, "creator": False,
                    "can_promote": bool(getattr(r, "add_admins", False)),
                    "can_invite": bool(getattr(r, "invite_users", False)),
                    "channel_id": _chan_id, "participants": _members}
        return {"ok": True, "user_id": me.id, "creator": False,
                "can_promote": False, "can_invite": False, "channel_id": _chan_id,
                "participants": _members}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:120]}
    finally:
        # client остаётся None, если упал сам connect_client —
        # тогда disconnect звать не на чем, и попытка добавляла лишний
        # AttributeError в лог поверх настоящей причины сбоя.
        if client is not None:
            try:
                await _safe_disconnect(client)
            except Exception:
                log_exc_swallow(log, "channel_admin_status: disconnect")


async def check_membership_and_admin(session_string: str, _acc: dict | None,
                                     group_ref: str) -> dict[str, Any]:
    """Готовность ОДНОГО аккаунта к инвайту в группу (пре-флайт).

    Различает состояния, которые раньше сливались в «не ответил»:
      no_connect — сессия/сеть (аккаунт не подключился);
      group_bad  — группа недоступна/не резолвится;
      not_member — подключился, но НЕ участник группы (инвайтить не сможет);
      member     — участник, но не админ (прямой инвайт зависит от прав группы);
      admin      — админ; can_promote=есть право «Назначать админов» (промоутер).
    Только чтение, аккаунт не меняется.
    """
    from services.account_manager import connect_client
    from telethon.tl.functions.channels import GetParticipantRequest
    from telethon.tl.types import ChannelParticipantCreator, ChannelParticipantAdmin
    from telethon.errors import UserNotParticipantError

    client = None
    try:
        # Пре-проверка: подключаемся быстро, без 29с-ретрая AUTH_KEY_DUPLICATED
        # (иначе readiness-эндпоинт висит до таймаута шлюза).
        client = await connect_client(session_string, _acc, "invite", retry_auth_dup=False)
    except Exception as exc:
        return {"state": "no_connect", "error": str(exc)[:120]}
    try:
        try:
            group = await _resolve_group_entity(client, group_ref, acc_id=(_acc or {}).get("id"))
        except Exception as exc:
            return {"state": "group_bad", "error": str(exc)[:120]}
        try:
            part = await asyncio.wait_for(
                client(GetParticipantRequest(channel=group, participant="me")),
                timeout=_ACTION_TIMEOUT)
        except UserNotParticipantError:
            return {"state": "not_member", "can_promote": False, "can_invite": False}
        p = part.participant
        if isinstance(p, ChannelParticipantCreator):
            return {"state": "admin", "creator": True, "can_promote": True, "can_invite": True}
        if isinstance(p, ChannelParticipantAdmin):
            r = getattr(p, "admin_rights", None)
            _add_admins = bool(getattr(r, "add_admins", False))
            return {"state": "admin" if _add_admins else "member",
                    "can_promote": _add_admins,
                    "can_invite": bool(getattr(r, "invite_users", False))}
        return {"state": "member", "can_promote": False, "can_invite": False}
    except Exception as exc:
        return {"state": "error", "error": str(exc)[:120]}
    finally:
        # client остаётся None, если упал сам connect_client —
        # тогда disconnect звать не на чем, и попытка добавляла лишний
        # AttributeError в лог поверх настоящей причины сбоя.
        if client is not None:
            try:
                await _safe_disconnect(client)
            except Exception:
                log_exc_swallow(log, "check_membership_and_admin: disconnect")


async def add_via_promote(session_string: str, _acc: dict | None, group_ref: str,
                          user_refs: list[str | int],
                          *, on_attempt=None) -> dict[str, Any]:
    """«Промоут-трюк»: добавить пользователя, выдав ему админку и тут же сняв.

    Когда прямой InviteToChannel блокируется приватностью, аккаунт-АДМИН с правом
    add_admins может добавить человека через EditAdmin (он становится участником),
    после чего снять права → остаётся обычным участником. Требует прав add_admins
    у вызывающего аккаунта (создатель/админ). Медленнее и заметнее обычного
    инвайта — только как запасной путь для заблокированных целей.
    """
    from services.account_manager import connect_client
    from telethon.tl.functions.channels import EditAdminRequest
    from telethon.tl.types import ChatAdminRights
    from telethon.errors import (
        UserAlreadyParticipantError, PeerFloodError, FloodWaitError,
        UserPrivacyRestrictedError, ChatAdminRequiredError, RightForbiddenError,
    )

    def _grant_rights(anon: bool):
        return ChatAdminRights(
            post_messages=False, edit_messages=False, delete_messages=False,
            ban_users=False, invite_users=True, pin_messages=False, add_admins=False,
            manage_call=False, other=False, change_info=False,
            # Анонимно: цель на короткое время становится админом (промоут-трюк) —
            # без anonymous её имя мелькнёт в списке админов чата даже на секунды,
            # лишний след для владельца канала/детекта.
            anonymous=anon,
            manage_topics=False)

    _grant = _grant_rights(True)
    # Анонимность передать может только тот, у кого она есть: инвайтеру права
    # выдаёт промоутер-не-создатель, и анонимности у инвайтера часто нет.
    # Тогда Telegram отвечает RIGHT_FORBIDDEN на КАЖДУЮ цель, и трюк списывал
    # в провал весь батч. Один раз откатываемся на неанонимную выдачу.
    _grant_anon = True
    _revoke = ChatAdminRights(
        post_messages=False, edit_messages=False, delete_messages=False,
        ban_users=False, invite_users=False, pin_messages=False, add_admins=False,
        manage_call=False, other=False, change_info=False, anonymous=False,
        manage_topics=False)

    client = None
    ok, failed = 0, 0
    errors: list[str] = []
    peer_flood = False
    flood_wait = 0
    no_rights = False  # у вызывающего нет add_admins — проблема аккаунта, не группы
    chat_full = False  # канал упёрся в лимит участников — не вина цели, помечаем full
    # Кто РЕАЛЬНО добавлен трюком — нужно вызывающему, чтобы понять, кого трюк
    # так и не взял (для финального фолбэка — ссылка в ЛС, см. op_worker
    # _exec_mass_invite). Раньше вызывающий узнавал только общее число ok/failed
    # и НЕ МОГ отличить, кто именно из user_refs добавлен, а кто нет — при
    # частичном успехе помечал ВСЕХ целей пакета как обработанных (дубль-баг:
    # реально не добавленные никогда не получали повторной попытки).
    succeeded: list = []
    # Добавлены, но права админа с них снять не удалось (флуд/обрыв на снятии).
    admins_left: list = []
    # Как в invite_batch: цели, до которых не дошло (флуд/нет прав/обрыв), и
    # короткие паузы, пережитые на месте, — исполнителю для очереди и пульса.
    untried_from = len(user_refs)
    _cur = 0
    _flood_retried = False
    short_floods: list[int] = []
    try:
        client = await connect_client(session_string, _acc, "invite")
        group = await _resolve_group_entity(client, group_ref, acc_id=(_acc or {}).get("id"))
        _i = 0
        while _i < len(user_refs):
            ref = user_refs[_i]
            _cur = _i
            try:
                user = await asyncio.wait_for(
                    client.get_entity(_coerce_user_ref(ref)), timeout=_ACTION_TIMEOUT)
                # Выдать минимальную админку → человек добавлен в чат…
                await _attempt(on_attempt, [ref])
                await asyncio.wait_for(
                    client(EditAdminRequest(channel=group, user_id=user,
                                            admin_rights=_grant, rank="")),
                    timeout=_ACTION_TIMEOUT)
                await asyncio.sleep(random.uniform(1.0, 2.0))
                # …и сразу снять права → остаётся обычным участником. Снятие —
                # отдельно от выдачи: раньше флуд или обрыв на снятии уходил в
                # общий разбор как «цель не добавлена», хотя человек УЖЕ в чате,
                # и — главное — оставался анонимным админом с правом приглашать
                # в канале владельца. Теперь он засчитан добавленным, а несостоявшееся
                # снятие отдаётся наверх в admins_left (исполнитель повторит его).
                _rev_err = await _revoke_admin(client, group, user, _revoke)
                ok += 1
                succeeded.append(ref)
                if _rev_err is not None:
                    admins_left.append(ref)
                    _en = type(_rev_err).__name__
                    if _en == "PeerFloodError":
                        peer_flood = True
                        untried_from = _cur + 1
                        errors.append("account error: peer flood")
                        break
                    if _en == "FloodWaitError":
                        flood_wait = int(getattr(_rev_err, "seconds", 0) or 60)
                        untried_from = _cur + 1
                        errors.append(f"account error: flood wait {flood_wait}s")
                        break
                # Между людьми одного батча пауз нет (владелец, 16.12.2026):
                # темп держится паузой между батчами.
            except UserAlreadyParticipantError:
                ok += 1
                succeeded.append(ref)
            except ChatAdminRequiredError:
                # У ЭТОГО аккаунта нет add_admins — проблема аккаунта, не группы.
                # no_rights → вызывающий выдаёт ему add_admins и продолжает, а не
                # рушит операцию (как в invite_batch).
                no_rights = True
                untried_from = _cur
                errors.append("account error: нет прав add_admins для промоут-трюка")
                break
            except PeerFloodError:
                peer_flood = True
                untried_from = _cur
                errors.append("account error: peer flood")
                break
            except FloodWaitError as e:
                _fw = int(getattr(e, "seconds", 60) or 60)
                if _fw > _MAX_FLOOD_INLINE:
                    flood_wait = _fw
                    untried_from = _cur
                    errors.append(f"account error: flood wait {_fw}s")
                    break
                short_floods.append(_fw)
                await asyncio.sleep(min(_fw, 60))
                if not _flood_retried:
                    _flood_retried = True
                    continue
                failed += 1
                errors.append(f"{ref}: flood wait {_fw}s")
            except UserPrivacyRestrictedError:
                # Даже трюк не всегда обходит приватность — честно считаем провалом.
                failed += 1
                errors.append(f"{ref}: privacy (промоут-трюк не помог)")
            except RightForbiddenError:
                if _grant_anon:
                    # Повтор ЭТОЙ ЖЕ цели без анонимности — она не отклонена.
                    _grant_anon = False
                    _grant = _grant_rights(False)
                    continue
                # И без анонимности нельзя: у инвайтера нет права «Добавлять
                # участников», которое трюк выдаёт цели. Беда аккаунта, не цели —
                # как ChatAdminRequired: вызывающий выдаст ему права.
                no_rights = True
                untried_from = _cur
                errors.append("account error: нет прав выдать цели «Добавлять участников»")
                break
            except Exception as e:
                # Канал физически полон (лимит участников Telegram) — это беда
                # ЧАТА, а не цели: прекращаем трюк, текущую и остаток возвращаем
                # в очередь (их доинвайтит следующий канал резерва или повтор),
                # в failed НЕ пишем. Иначе сотни невиновных целей списывались в
                # «Ошибка: maximum number of users exceeded» (жалоба владельца).
                if classify_invite_error(e) == FAIL_CHAT_FULL:
                    chat_full = True
                    untried_from = _cur
                    errors.append("group error: в чате достигнут лимит участников Telegram")
                    break
                if is_link_failure(e):
                    # Связь, а не цель: текущая и хвост — в очередь прогона.
                    untried_from = _cur
                    _log_link_lost(client, _acc, "invite_promote", e, _cur,
                                   len(user_refs))
                    errors.append(f"account error: связь с Telegram оборвалась "
                                  f"({type(e).__name__})")
                    break
                log.warning("add_via_promote failed: %s", e)
                failed += 1
                errors.append(f"{ref}: {str(e)[:80]}")
            _i += 1
            _flood_retried = False
    except Exception as exc:
        untried_from = min(untried_from, _cur)
        # Как в invite_batch: флуд во время резолва группы не должен маскироваться
        # под «connect» с flood_wait=0 — иначе вызывающий не поставит cooldown.
        _en = type(exc).__name__
        if _en == "PeerFloodError":
            peer_flood = True
        elif _en == "FloodWaitError":
            flood_wait = int(getattr(exc, "seconds", 0) or 0)
        log.warning("add_via_promote connect/group error: %s", exc)
        errors.append(f"connect: {str(exc)[:100]}")
    finally:
        # client остаётся None, если упал сам connect_client —
        # тогда disconnect звать не на чем, и попытка добавляла лишний
        # AttributeError в лог поверх настоящей причины сбоя.
        if client is not None:
            try:
                await _safe_disconnect(client)
            except Exception:
                log_exc_swallow(log, "add_via_promote: disconnect")

    _done = {str(r) for r in succeeded}
    still_blocked = [r for r in user_refs if str(r) not in _done]
    return {"ok": ok, "failed": failed, "peer_flood": peer_flood,
            "flood_wait": flood_wait, "errors": errors, "no_rights": no_rights,
            "chat_full": chat_full,
            "still_blocked": still_blocked,
            "untried": list(user_refs[untried_from:]),
            "short_floods": short_floods,
            "admins_left": admins_left}


async def _revoke_admin(client, group, user, rights):
    """Снять выданную трюком админку. None — снята, иначе исключение последней попытки.

    Короткую паузу Telegram пережидаем и пробуем ещё раз: оставить постороннего
    человека админом канала хуже, чем подождать минуту.
    """
    from telethon.tl.functions.channels import EditAdminRequest

    last = None
    for _attempt in range(2):
        try:
            await asyncio.wait_for(
                client(EditAdminRequest(channel=group, user_id=user,
                                        admin_rights=rights, rank="")),
                timeout=_ACTION_TIMEOUT)
            return None
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 — решение принимает вызывающий
            last = e
            _fw = int(getattr(e, "seconds", 0) or 0) if type(e).__name__ == "FloodWaitError" else 0
            if _fw and _fw <= _MAX_FLOOD_INLINE:
                await asyncio.sleep(_fw)
                continue
            if type(e).__name__ in ("FloodWaitError", "PeerFloodError"):
                break
            await asyncio.sleep(random.uniform(1.0, 2.0))
    log.warning("промоут-трюк: права админа не сняты: %s", last)
    return last


async def revoke_promoted(session_string: str, _acc: dict | None, group_ref: str,
                          user_refs: list) -> dict[str, Any]:
    """Повторно снять админку с людей, у которых промоут-трюк её не снял.

    Возвращает {"revoked": [...], "left": [...]} — left остаётся админами, о них
    нужно сказать оператору.
    """
    from services.account_manager import connect_client
    from telethon.tl.types import ChatAdminRights

    rights = ChatAdminRights(
        post_messages=False, edit_messages=False, delete_messages=False,
        ban_users=False, invite_users=False, pin_messages=False, add_admins=False,
        manage_call=False, other=False, change_info=False, anonymous=False,
        manage_topics=False)
    revoked: list = []
    left: list = list(user_refs)
    client = None
    try:
        client = await connect_client(session_string, _acc, "invite")
        group = await _resolve_group_entity(client, group_ref, acc_id=(_acc or {}).get("id"))
        for ref in list(user_refs):
            user = await asyncio.wait_for(
                client.get_entity(_coerce_user_ref(ref)), timeout=_ACTION_TIMEOUT)
            err = await _revoke_admin(client, group, user, rights)
            if err is not None:
                if type(err).__name__ in ("FloodWaitError", "PeerFloodError"):
                    break
                continue
            revoked.append(ref)
            left.remove(ref)
            await asyncio.sleep(random.uniform(1.0, 2.5))
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        log.warning("revoke_promoted: %s", exc)
    finally:
        if client is not None:
            try:
                await _safe_disconnect(client)
            except Exception:
                log_exc_swallow(log, "revoke_promoted: disconnect")
    return {"revoked": revoked, "left": left}


async def export_group_invite_link(session_string: str, _acc: dict | None,
                                   group_ref: str) -> str:
    """Экспортировать ссылку-приглашение группы/канала. Возвращает '' при сбое.

    Использует общий резолвер группы (публичный @/приват-ссылка), поэтому работает
    и для @username, и для t.me/+HASH. Нужны права «Пригласительные ссылки» у
    аккаунта (обычно есть у создателя/админа).
    """
    from services.account_manager import connect_client
    from telethon.tl.functions.messages import ExportChatInviteRequest

    client = None
    try:
        client = await connect_client(session_string, _acc, "invite")
        group = await _resolve_group_entity(client, group_ref, acc_id=(_acc or {}).get("id"))
        result = await asyncio.wait_for(
            client(ExportChatInviteRequest(peer=group)), timeout=_ACTION_TIMEOUT)
        return getattr(result, "link", "") or ""
    except Exception as e:
        log.warning("export_group_invite_link error: %s", e)
        return ""
    finally:
        # client остаётся None, если упал сам connect_client —
        # тогда disconnect звать не на чем, и попытка добавляла лишний
        # AttributeError в лог поверх настоящей причины сбоя.
        if client is not None:
            try:
                await _safe_disconnect(client)
            except Exception:
                log_exc_swallow(log, "export_group_invite_link: disconnect")


# Шаблон сообщения со ссылкой-приглашением (по умолчанию). {link} обязателен.
DEFAULT_LINK_INVITE_TEXT = "Привет! Приглашаю в наш чат: {link}"


async def invite_via_link_batch(session_string: str, _acc: dict | None,
                                invite_link: str, user_refs: list[str | int],
                                message_text: str | None = None,
                                pace_mult: float = 1.0,
                                *, on_attempt=None) -> dict[str, Any]:
    """«Мягкий» инвайт: разослать пользователям ссылку-приглашение в ЛС.

    Не добавляет насильно — отправляет каждому цель ссылку на вступление, человек
    заходит сам. Полностью обходит приватность «кто может добавлять» (пользователь
    вступает добровольно) и наименее опасен для аккаунтов из всех методов, но
    зависит от готовности человека кликнуть. `ok` здесь = ссылка ДОСТАВЛЕНА (не
    гарантирует вступление). Ограничитель — PeerFlood (лимит на рассылку в ЛС).

    Текст разворачивается spintax'ом ДЛЯ КАЖДОЙ ЦЕЛИ отдельно. Раньше он
    вычислялся один раз до цикла, и весь флот слал побайтово одинаковое
    сообщение сотням людей — самая узнаваемая подпись спама, какая бывает, и
    именно в методе, который продукт называет «безопаснее всего». Движок spintax
    в проекте есть и используется рассылкой; здесь он просто не вызывался.
    """
    from services.account_manager import send_dm
    from services.dm_engine import expand_spintax

    tpl = (message_text or DEFAULT_LINK_INVITE_TEXT)
    if "{link}" not in tpl:
        tpl = tpl.rstrip() + "\n{link}"

    # Тот же смысл, что у invite_batch: режим темпа обязан влиять на паузы, но не
    # обнулять их — безпаузная рассылка в ЛС ловит PeerFlood мгновенно.
    _pm = max(0.35, float(pace_mult or 1.0))

    ok, failed = 0, 0
    errors: list[str] = []
    privacy_failed: list = []
    peer_flood = False
    flood_wait = 0
    fail_kinds: dict[str, int] = {}

    def _note(kind: str) -> None:
        fail_kinds[kind] = fail_kinds.get(kind, 0) + 1

    # Плейсхолдер прячем от spintax'а меткой без фигурных скобок: для лексера
    # `{link}` — это группа из одного варианта, и он честно раскрывает её в слово
    # «link», съедая место под ссылку. Ссылку тоже нельзя подставлять до разбора:
    # в хэше приват-ссылки встречаются символы, ломающие лексер.
    _LINK_SLOT = "\x00LINKSLOT\x00"
    _tpl_masked = tpl.replace("{link}", _LINK_SLOT)

    # Как в invite_batch: кому ссылку так и не отправили из-за флуда аккаунта,
    # возвращаются исполнителю — их возьмёт другой отправитель.
    untried_from = len(user_refs)
    short_floods: list[int] = []
    _flood_retried = False
    _i = 0
    while _i < len(user_refs):
        ref = user_refs[_i]
        text = expand_spintax(_tpl_masked).replace(_LINK_SLOT, invite_link)
        try:
            await _attempt(on_attempt, [ref])
            res = await asyncio.wait_for(
                send_dm(session_string, str(ref), text, _acc=_acc), timeout=45)
        except Exception as e:
            failed += 1
            _note(classify_invite_error(e))
            errors.append(f"{ref}: {str(e)[:80]}")
            # Пауза нужна и после отказа. Раньше sleep стоял только на успешной
            # ветке, поэтому серия отказов (а приватность отвечает быстро)
            # прогоняла цикл без единой задержки — ровно тот всплеск частоты,
            # из-за которого прилетает PeerFlood.
            await asyncio.sleep(random.uniform(2.5, 5.0) * _pm)
            _i += 1
            _flood_retried = False
            continue
        if res.get("ok"):
            ok += 1
            await asyncio.sleep(random.uniform(2.5, 5.0) * _pm)
            _i += 1
            _flood_retried = False
            continue
        # Ошибки send_dm: privacy / peer_flood / flood_wait / прочее.
        if res.get("peer_flood"):
            # Флуд — отказ отправителю, а не человеку: ссылку он не получил и
            # не отклонял. Возвращаем его исполнителю (untried).
            peer_flood = True
            untried_from = _i
            errors.append("account error: peer flood")
            break
        _fw = int(res.get("flood_wait") or 0)
        if _fw:
            if _fw > _MAX_FLOOD_INLINE:
                flood_wait = _fw
                untried_from = _i
                errors.append(f"account error: flood wait {_fw}s")
                break
            # Короткую паузу пережидаем и шлём ЭТОМУ ЖЕ человеку ещё раз.
            # Раньше цикл шёл дальше — ссылку он так и не получал.
            short_floods.append(_fw)
            await asyncio.sleep(min(_fw, 60))
            if not _flood_retried:
                _flood_retried = True
                continue
            failed += 1
            _note(FAIL_FLOOD)
            errors.append(f"{ref}: flood wait {_fw}s")
            _i += 1
            _flood_retried = False
            continue
        failed += 1
        # Причина отказа — той же классификацией, что у прямого инвайта: иначе
        # отчёт по «ссылке в ЛС» остаётся в корзине «прочее», хотя в нём ровно
        # те же случаи (приватность ЛС, мёртвая цель, блокировка).
        _err = str(res.get("error") or "")
        _kind = classify_invite_error(ValueError(_err)) if _err else FAIL_OTHER
        if "приватн" in _err.lower() or "privacy" in _err.lower():
            _kind = FAIL_PRIVACY
        _note(_kind)
        if _kind in (FAIL_PRIVACY, FAIL_NOT_MUTUAL):
            privacy_failed.append(ref)
        errors.append(f"{ref}: {FAIL_LABELS.get(_kind) if _kind != FAIL_OTHER else _err[:80]}")
        await asyncio.sleep(random.uniform(2.5, 5.0) * _pm)
        _i += 1
        _flood_retried = False

    return {"ok": ok, "failed": failed, "peer_flood": peer_flood,
            "flood_wait": flood_wait, "errors": errors,
            "privacy_failed": privacy_failed, "no_rights": False,
            "fail_kinds": fail_kinds,
            "untried": list(user_refs[untried_from:]),
            "short_floods": short_floods}


# ── Добавление по номерам телефонов ──────────────────────────────────────────

async def invite_by_phones(
    session_string: str,
    _acc: dict | None,
    group_ref: str,
    phones: list[str],
    skip_keys=None,
    *,
    on_attempt=None,
) -> dict[str, Any]:
    """Добавить список номеров телефонов в группу.

    Алгоритм: ImportContactsRequest → получить user_id → InviteToChannel → DeleteContacts.

    skip_keys — ключи сравнения уже приглашённых в эту группу (@username в
    нижнем регистре, числовой id). Номер — лишь один из адресов человека: тот
    же человек мог быть приглашён по @username или прийти в аудиторию и
    номером, и именем. Импорт номера раскрывает его username и id — по ним и
    сверяемся, а приглашённых возвращаем под всеми адресами (invited_aliases),
    чтобы и обратный путь — сначала номер, потом @username — не звал дважды.
    """
    from services.account_manager import connect_client
    from telethon.tl.functions.channels import InviteToChannelRequest
    from telethon.tl.functions.contacts import ImportContactsRequest, DeleteContactsRequest
    from telethon.tl.types import InputPhoneContact
    from telethon.errors import (
        UserPrivacyRestrictedError,
        UserAlreadyParticipantError,
        PeerFloodError,
        FloodWaitError,
        ChatAdminRequiredError,
        ChatWriteForbiddenError,
    )

    client = None
    ok, failed = 0, 0
    errors: list[str] = []
    peer_flood = False
    flood_wait = 0
    group_broken = False
    no_rights = False  # у ЭТОГО аккаунта нет прав админа (проблема аккаунта, не группы)
    imported_users: list = []
    invited_phones: list[str] = []   # номера, реально добавленные (для дедупа впредь)
    _uid_to_phone: dict = {}          # user_id → исходный номер (по client_id)
    _resolved_phones: set = set()     # номера, которые Telegram сопоставил юзеру
    untried_phones: list[str] = []    # не дошли из-за флуда/прав — вернуть в очередь
    account_dead = False              # забанен/отозван сам инвайтер
    account_dead_reason = ""
    link_lost = False                 # оборвалась связь с Telegram
    short_floods: list[int] = []      # короткие паузы, пережитые на месте
    _connected_ok = False             # дошли ли до приглашения вообще
    invited_aliases: list[str] = []   # @username и id приглашённых по номеру
    already_phones: list[str] = []    # номер новый, а человек уже приглашён иначе
    _skip = {str(k).lower() for k in (skip_keys or ())}
    _turn = None

    def _aliases(u) -> list[str]:
        out = []
        if getattr(u, "username", None):
            out.append("@" + str(u.username))
        if getattr(u, "id", None):
            out.append(str(u.id))
        return out

    try:
        client = await connect_client(session_string, _acc, "invite")
        group = await _resolve_group_entity(client, group_ref, acc_id=(_acc or {}).get("id"))

        # Импортируем контакты
        contacts = [
            InputPhoneContact(client_id=i, phone=p, first_name="u", last_name="")
            for i, p in enumerate(phones)
        ]
        _req = ImportContactsRequest(contacts=contacts)
        await _pace_turn(client, _req)
        result = await asyncio.wait_for(client(_req), timeout=_ACTION_TIMEOUT)
        imported_users = list(result.users)
        # client_id → номер: какие именно номера Telegram сопоставил юзеру (по нему
        # различаем «добавлен» и «не найден», а не только считаем разницу длин).
        for _imp in (getattr(result, "imported", None) or []):
            _ci = getattr(_imp, "client_id", None)
            if _ci is not None and 0 <= int(_ci) < len(phones):
                _uid_to_phone[getattr(_imp, "user_id", None)] = phones[int(_ci)]
                _resolved_phones.add(phones[int(_ci)])
        log.info("invite_by_phones: imported %d/%d users", len(imported_users), len(phones))
        _connected_ok = True

        # Батч — одно действие (владелец, 16.12.2026): все найденные по номерам
        # люди уходят ОДНИМ запросом, как в клиенте Telegram. Поштучно — только
        # откат (ошибка про одну цель, обычный чат, выключатель), и тоже без
        # пауз между людьми.
        _turn = _BatchTurn(client)
        _loop_users = imported_users
        from services import mass_rollout as _rollout
        _pairs = []
        for user in imported_users:
            _ph = _uid_to_phone.get(getattr(user, "id", None))
            _al = _aliases(user)
            if _skip and any(a.lower() in _skip for a in _al):
                continue
            _pairs.append(((_ph or (_al[0] if _al else str(getattr(user, "id", "")))),
                           user, _ph, _al))
        if (len(_pairs) > 1 and not _is_basic_chat(group)
                and not _rollout.bulk_env_off() and not _rollout.bulk_breaker_open()):
            _bk = await _try_bulk_invite(
                client, group, [r for r, *_ in _pairs], lambda _k: None,
                on_attempt=on_attempt, resolved=[(r, u) for r, u, *_ in _pairs],
                turn=_turn, chunk=_rollout.bulk_max_batch())
            _rollout.record_bulk_batch(
                "fallback" if _bk is None or _bk.get("fallback")
                else "peer_flood" if _bk.get("peer_flood")
                else "flood_wait" if _bk.get("flood_wait")
                else "fatal" if _bk.get("no_rights") else "ok")
            if _bk is not None:
                _added = {str(x) for x in (_bk.get("added") or [])}
                _priv = {str(x) for x in (_bk.get("privacy_failed") or [])}
                _untr = {str(x) for x in (_bk.get("untried") or [])}
                _fb = {str(x) for x in (_bk.get("fallback") or [])}
                for r, u, _ph, _al in _pairs:
                    if r in _added:
                        ok += 1
                        if _ph:
                            invited_phones.append(_ph)
                        invited_aliases.extend(_al)
                    elif r in _priv:
                        failed += 1
                    elif r in _untr and _ph:
                        untried_phones.append(_ph)
                for _e in _bk.get("errors") or []:
                    if str(_e).startswith(("account error", "group error")):
                        errors.append(str(_e))
                short_floods.extend(_bk.get("short_floods") or [])
                peer_flood = peer_flood or bool(_bk.get("peer_flood"))
                flood_wait = flood_wait or int(_bk.get("flood_wait") or 0)
                no_rights = no_rights or bool(_bk.get("no_rights"))
                if _bk.get("stop") is not None:
                    account_dead, account_dead_reason, _msg = _stop_flags(_bk["stop"])
                    link_lost = not account_dead
                    errors.append(_msg)
                elif (_bk.get("untried") and not (peer_flood or flood_wait or no_rights)):
                    group_broken = True
                # Хвост после ошибки про одну цель — поштучно ниже.
                _loop_users = [u for r, u, *_ in _pairs if r in _fb]

        for _ui, user in enumerate(_loop_users):
            if peer_flood or flood_wait or group_broken or no_rights:
                # Номера, до которых не дошло: флуд/права — беда аккаунта, а не
                # человека. Исполнитель вернёт их в очередь другому аккаунту.
                untried_phones.extend(
                    _p for _p in (_uid_to_phone.get(getattr(_u, "id", None))
                                  for _u in _loop_users[_ui:]) if _p)
                break
            _ph = _uid_to_phone.get(getattr(user, "id", None))
            _al = _aliases(user)
            if _skip and any(a.lower() in _skip for a in _al):
                if _ph:
                    already_phones.append(_ph)
                continue
            _fl_retried = False
            while True:
                try:
                    await _attempt(on_attempt, [_ph] if _ph else _al)
                    _req = _invite_request(group, user)
                    await _turn.before(_req)
                    try:
                        await asyncio.wait_for(client(_req), timeout=_ACTION_TIMEOUT)
                    finally:
                        _turn.after()
                    ok += 1
                    if _ph:
                        invited_phones.append(_ph)
                    invited_aliases.extend(_al)
                except UserAlreadyParticipantError:
                    ok += 1
                    if _ph:
                        invited_phones.append(_ph)
                    invited_aliases.extend(_al)
                except (ChatAdminRequiredError, ChatWriteForbiddenError):
                    # Права — проблема ЭТОГО аккаунта, не группы. no_rights → вызывающий
                    # выводит аккаунт из круга и продолжает аккаунтами с правами (как в
                    # invite_batch), а не рушит всю операцию.
                    no_rights = True
                    untried_phones.extend(
                        _p for _p in (_uid_to_phone.get(getattr(_u, "id", None))
                                      for _u in _loop_users[_ui:]) if _p)
                    errors.append("account error: у аккаунта нет прав добавлять участников "
                                  "(не админ / права ещё не применились)")
                except UserPrivacyRestrictedError:
                    failed += 1
                except PeerFloodError:
                    peer_flood = True
                    untried_phones.extend(
                        _p for _p in (_uid_to_phone.get(getattr(_u, "id", None))
                                      for _u in _loop_users[_ui:]) if _p)
                    errors.append("account error: peer flood — аккаунт ограничен")
                except FloodWaitError as e:
                    _fw = int(getattr(e, "seconds", 60) or 60)
                    if _fw > _MAX_FLOOD_INLINE:
                        flood_wait = _fw  # длинный флуд → стоп, не инвайтим во время флуда
                        untried_phones.extend(
                            _p for _p in (_uid_to_phone.get(getattr(_u, "id", None))
                                          for _u in _loop_users[_ui:]) if _p)
                        errors.append(f"account error: flood wait {_fw}s")
                    else:
                        short_floods.append(_fw)
                        await asyncio.sleep(min(_fw, 60))
                        if not _fl_retried:
                            # Короткую паузу пережили — повторяем ЭТОТ номер: раньше
                            # он сразу шёл в отказы, хотя его никто не отклонял.
                            _fl_retried = True
                            continue
                        failed += 1
                except Exception as e:
                    _kind = classify_invite_error(e)
                    if is_link_failure(e) or _kind == FAIL_SELF_BAN:
                        # Не отказ по номеру: оборвалась связь или забанен/отозван
                        # САМ инвайтер. Раньше номер шёл в отказы, а цикл шёл
                        # дальше по тому же мёртвому соединению/аккаунту и
                        # списывал весь остаток пачки. Текущий и хвост — в
                        # очередь прогона другому аккаунту.
                        untried_phones.extend(
                            _p for _p in (_uid_to_phone.get(getattr(_u, "id", None))
                                          for _u in _loop_users[_ui:]) if _p)
                        _en = type(e).__name__
                        if _kind == FAIL_SELF_BAN:
                            account_dead = True
                            account_dead_reason = (
                                "session" if _en.startswith("AuthKey") or "Session" in _en
                                else "channel_ban" if _en == "UserBannedInChannelError"
                                else "banned")
                            errors.append(
                                f"account error: инвайтер заблокирован/отозван ({_en})")
                        else:
                            link_lost = True
                            errors.append(
                                f"account error: связь с Telegram оборвалась ({_en})")
                    else:
                        log.warning('invite failed: %s', e)
                        failed += 1
                        errors.append(str(e)[:80])
                break
            if peer_flood or flood_wait or no_rights or account_dead or link_lost:
                break

        # Удаляем импортированные контакты
        if imported_users:
            try:
                await asyncio.wait_for(
                    client(DeleteContactsRequest(id=imported_users)),
                    timeout=_ACTION_TIMEOUT,
                )
            except Exception as e:
                log_exc_swallow(log, "invite_by_phones: import")

        # Номера, которые Telegram НЕ сопоставил юзеру — не найдены (не в Telegram).
        # Их НЕ помечаем приглашёнными: человек может зарегистрироваться позже.
        not_found_phones = [p for p in phones if p not in _resolved_phones]
        not_found = len(not_found_phones)
        if not_found:
            failed += not_found
            errors.append(f"{not_found} номеров не зарегистрированы в Telegram")

    except Exception as exc:
        # Как в invite_batch: флуд на резолве группы не маскируем под обычную
        # ошибку — иначе исполнитель не поставит cooldown и не сработает стоп-кран.
        _en = type(exc).__name__
        if _en == "PeerFloodError":
            peer_flood = True
        elif _en == "FloodWaitError":
            flood_wait = int(getattr(exc, "seconds", 0) or 0)
        log.warning("invite_by_phones error: %s", exc)
        errors.append(str(exc)[:100])
        not_found_phones = []
        if not _connected_ok:
            # Не подключились / флуд на импорте контактов — ни один номер не тронут.
            untried_phones = list(phones)
    finally:
        if _turn is not None:
            _turn.close()
        # client остаётся None, если упал сам connect_client —
        # тогда disconnect звать не на чем, и попытка добавляла лишний
        # AttributeError в лог поверх настоящей причины сбоя.
        if client is not None:
            try:
                await _safe_disconnect(client)
            except Exception as e:
                log_exc_swallow(log, "invite_by_phones: disconnect")

    return {"ok": ok, "failed": failed, "peer_flood": peer_flood,
            "flood_wait": flood_wait, "errors": errors, "no_rights": no_rights,
            "account_dead": account_dead, "account_dead_reason": account_dead_reason,
            # Для дедупа впредь и честного пер-номер отчёта:
            "invited_phones": list(dict.fromkeys(invited_phones)),
            "not_found_phones": not_found_phones,
            "untried": list(dict.fromkeys(untried_phones)),
            "short_floods": short_floods,
            "invited_aliases": list(dict.fromkeys(invited_aliases)),
            "already_phones": list(dict.fromkeys(already_phones))}


# ── Утилиты ──────────────────────────────────────────────────────────────────

def parse_group_ref(text: str) -> str:
    """Normalize a user-typed group reference (@name / t.me/name / numeric ID /
    private invite link) to a canonical form _resolve_group_entity() can consume.

    Delegates public-vs-invite classification to account_manager's
    normalize_telegram_join_ref — the previous hand-rolled regex here matched
    "t.me/joinchat/HASH" as if "joinchat" were a public username, and didn't
    match "t.me/+HASH" at all (the plus sign isn't in its character class),
    silently corrupting every private invite link passed to this feature.
    """
    text = text.strip()
    if re.match(r"^-?\d+$", text):
        return text  # numeric chat ID — not a join ref, pass through as-is

    from services.account_manager import format_telegram_join_ref_display

    formatted = format_telegram_join_ref_display(text)
    return formatted or text


def validate_group_ref(text: str, strict: bool = True) -> tuple[bool, str]:
    """Похоже ли это на ссылку/имя чата. (ok, человеческая причина отказа).

    Раньше проверки не было вовсе: `normalize_telegram_join_ref` для ЛЮБОГО
    текста возвращает ("public", текст), поэтому опечатка вроде «мой чат»
    доходила до исполнителя как @мой чат. Дальше операция вставала в очередь,
    клеймила аккаунты, подключалась ими и падала на резолве — прогон и суточные
    лимиты сгорали на том, что видно на входе за миллисекунду.

    Проверяем ФОРМУ, а не существование чата: существование выясняет пре-флайт
    живым аккаунтом, здесь же ловим заведомо негодный ввод.

    strict=True — для точек ВВОДА (бот, мини-апп): человек прямо сейчас смотрит
    на поле и может исправить опечатку.
    strict=False — для ИСПОЛНИТЕЛЯ: там операция уже стоит в очереди, могла быть
    создана прежней версией или внешним API, и отказ по спорной форме превратил
    бы рабочий прогон в проваленный. В мягком режиме отсекается только заведомо
    невозможное — пустое, слишком длинное, с пробелами или нелатиницей, то есть
    введённое НАЗВАНИЕ чата вместо ссылки.
    """
    raw = (text or "").strip()
    if not raw:
        return False, "Укажите группу или канал"
    if len(raw) > 512:
        return False, "Слишком длинная ссылка на чат"
    # Числовой id чата (в т.ч. супергруппа -100…)
    if re.fullmatch(r"-?\d{5,20}", raw):
        return True, ""
    from services.account_manager import normalize_telegram_join_ref

    kind, value = normalize_telegram_join_ref(raw)
    if not value:
        return False, "Укажите группу или канал"
    if kind == "invite":
        # Хэш приват-ссылки: base64url, у Telegram он заметно длиннее 8 символов.
        if re.fullmatch(r"[A-Za-z0-9_-]{8,64}", value):
            return True, ""
        return False, ("Ссылка-приглашение выглядит обрезанной. Скопируйте её целиком: "
                       "https://t.me/+XXXXXXXX")
    # Публичное имя: буквы/цифры/подчёркивание, начинается с буквы.
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{3,31}", value):
        return True, ""
    if not strict:
        # Мягкий режим: не наше дело придираться к длине или дефису — Telegram
        # ответит сам. Отсекаем только то, чем ссылка быть не может.
        if re.search(r"\s", value) or re.search(r"[^\x00-\x7F]", value):
            return False, ("Похоже, это название чата, а не ссылка. Нужен @username, "
                           "ссылка t.me/… или числовой ID чата")
        return True, ""
    if re.search(r"[А-Яа-яЁё]", value):
        return False, ("Похоже, вы ввели название чата, а не ссылку. Нужен @username, "
                       "ссылка t.me/… или числовой ID чата")
    return False, ("Не похоже на чат: нужен @username (латиница, 4–32 символа), "
                   "ссылка t.me/… , приват-ссылка t.me/+… или числовой ID")


def parse_user_refs(text: str, limit: int = MAX_INVITE_LIST) -> list[str]:
    """Парсинг строки с @username или ID через запятую/пробел/перенос."""
    refs: list[str] = []
    for token in re.split(r"[,;\s\n]+", text.strip()):
        token = token.strip().lstrip("@")
        if not token:
            continue
        if re.match(r"^\d+$", token):
            refs.append(token)
        elif re.match(r"^[A-Za-z0-9_]{3,}$", token):
            refs.append(f"@{token}")
    return list(dict.fromkeys(refs))[:limit]


def parse_phones(text: str, limit: int = MAX_INVITE_LIST) -> list[str]:
    """Парсинг номеров телефонов: один номер на строку (или через запятую/;).

    Разделяем ТОЛЬКО по переносам/запятым/точке-с-запятой, а НЕ по пробелам —
    иначе «+7 999 123 45 67» разбивается на куски и теряется. Пробелы/скобки/
    дефисы внутри номера вычищаются."""
    phones: list[str] = []
    for token in re.split(r"[,;\n\r]+", text.strip()):
        token = re.sub(r"[^\d+]", "", token)
        if len(token) >= 10:
            if not token.startswith("+"):
                token = "+" + token
            phones.append(token)
    return list(dict.fromkeys(phones))[:limit]


# Telegram user-ID сейчас укладывается в 10 цифр (< 10^10); телефон в формате
# E.164 со страновым кодом — это 11–15 цифр. Поэтому чисто цифровой токен без «+»
# из 11+ цифр — это номер телефона, потерявший ведущий «+», а не ID.
_PHONE_MIN_DIGITS = 11


def _looks_like_bare_phone(token: str) -> bool:
    """True, если токен — телефон без «+»: только цифры и длина ≥ _PHONE_MIN_DIGITS.

    Не трогает @username и короткие числовые ID: у них либо есть буквы/@, либо
    цифр ≤ 10.
    """
    return token.isdigit() and len(token) >= _PHONE_MIN_DIGITS


_PHONE_MAX_DIGITS = 15  # E.164 — максимум 15 цифр вместе со страновым кодом
# Токен-ref, который примет parse_user_refs: числовой ID или @username ≥ 3 симв.
_REF_TOKEN_RE = re.compile(r"^(?:\d+|[A-Za-z0-9_]{3,})$")


def _digits(s: str) -> str:
    return re.sub(r"\D", "", s or "")


def classify_invite_list(raw: str) -> dict[str, list[str]]:
    """Разобрать вставленный список на телефоны / @username-ID / нераспознанное.

    Возвращает ``{"phones": [...], "user_refs": [...], "unrecognized": [...]}``.
    Устойчив к человеческому вводу:
      * строка-телефон в любом формате (``+7 999 123-45-67``, ``7(911)149-11-99``)
        распознаётся целиком — разделители внутри номера не рвут его на куски;
      * несколько токенов в строке через пробел (``@a @b 12345``) разбираются
        по отдельности;
      * «+» ИЛИ 11–15 цифр → телефон; числовой токен ≤10 цифр → ID; ``@name`` или
        буквенно-цифровое имя ≥3 симв. → @username; остальное — в ``unrecognized``
        (чтобы показать пользователю, что именно не понято, а не молча потерять).
    """
    phones_src: list[str] = []
    refs_src: list[str] = []
    unrec: list[str] = []
    # Делим на «строки» по переносам/запятым/точкам-с-запятой, НЕ по пробелам —
    # иначе форматированный номер разорвётся на части.
    for line in re.split(r"[\n,;]+", (raw or "").strip()):
        line = line.strip()
        if not line:
            continue
        has_alpha = any(c.isalpha() for c in line)
        d = _digits(line)
        # Одиночный номер в строке (с «+» или без), возможно с форматированием.
        # Кладём УЖЕ нормализованные цифры ("+"+d), а не сырую строку: parse_phones
        # режет по пробелам, и "+7 (999) 123-45-67" иначе распалось бы на куски.
        if not has_alpha and "@" not in line:
            if line.startswith("+") and 10 <= len(d) <= _PHONE_MAX_DIGITS:
                phones_src.append("+" + d)
                continue
            if _PHONE_MIN_DIGITS <= len(d) <= _PHONE_MAX_DIGITS:
                phones_src.append("+" + d)
                continue
        # Иначе — несколько токенов через пробел: классифицируем каждый.
        for tok in line.split():
            if not tok:
                continue
            td = _digits(tok)
            if tok.startswith("+"):
                (phones_src if 10 <= len(td) <= _PHONE_MAX_DIGITS else unrec).append(tok)
            elif tok.isdigit() and _PHONE_MIN_DIGITS <= len(tok) <= _PHONE_MAX_DIGITS:
                phones_src.append(tok)
            elif _REF_TOKEN_RE.match(tok.lstrip("@")):
                refs_src.append(tok)
            else:
                unrec.append(tok)
    return {
        # phones_src уже нормализованы ("+"+цифры). Склеиваем через ПЕРЕНОС, а не
        # пробел: parse_phones теперь делит по переносам/запятым (не по пробелам),
        # иначе все номера слиплись бы в одно гигантское число.
        "phones": parse_phones("\n".join(phones_src)),
        "user_refs": parse_user_refs("\n".join(refs_src)),
        "unrecognized": unrec[:50],
    }


def split_invite_targets(raw: str) -> tuple[list[str], list[str]]:
    """Разбить вставленный список на (user_refs, phones), взаимоисключающе.

    Тонкая обёртка над :func:`classify_invite_list` (единый источник правды
    классификации) — сохраняет прежнюю сигнатуру для инвайт-эндпоинта и тестов.
    Числовой ID (≤10 цифр) не попадает в телефоны → нет двойного инвайта.
    """
    r = classify_invite_list(raw)
    return r["user_refs"], r["phones"]


async def _safe_disconnect(client):
    """Закрытие сокета с потолком — зависший teardown не морозит операцию.
    Делегирует account_manager.safe_disconnect (ленивый импорт: без цикла)."""
    from services.account_manager import safe_disconnect
    await safe_disconnect(client)
