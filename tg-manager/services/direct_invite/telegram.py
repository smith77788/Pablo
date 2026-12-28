"""Единственное место пакета, которое говорит с Telegram.

Каждый ответ приводится к одному из шести видов (belief.ANSWER_KEEPS). Главное
правило классификации: всё, что не является явным ответом сервера про этого
человека или про аккаунт, — `lost`. Сомнение не превращается ни в отказ, ни в успех.
"""
from __future__ import annotations

import asyncio
import time

from services.direct_invite.belief import LOG_KEEPS_S

_TIMEOUT = 20
_LOG_PAGE = 100

_REFUSED = {     # ответ про человека или чат: добавить именно его нельзя
    "UserPrivacyRestrictedError": "privacy", "UserNotMutualContactError": "not_mutual",
    "UserChannelsTooMuchError": "too_many_chats", "UserKickedError": "kicked",
    "UserBlockedError": "blocked", "YouBlockedUserError": "blocked",
    "InputUserDeactivatedError": "gone", "UserBotError": "bot", "BotGroupsBlockedError": "bot",
    "BotsTooMuchError": "bot", "UsersTooMuchError": "chat_full", "ChatMemberAddFailedError": "rejected",
    "UserIdInvalidError": "unresolved",
}
_ACCOUNT = {     # до человека дело не дошло: отказано самому аккаунту
    "PeerFloodError": "peer_flood", "FloodWaitError": "flood_wait",
    "ChatAdminRequiredError": "no_rights", "ChatWriteForbiddenError": "no_rights",
    "ChannelPrivateError": "no_access", "ChannelInvalidError": "no_access",
    "UserBannedInChannelError": "peer_flood", "AuthKeyUnregisteredError": "session",
    "AuthKeyDuplicatedError": "session", "SessionRevokedError": "session",
    "SessionExpiredError": "session", "UserDeactivatedError": "session",
    "UserDeactivatedBanError": "session",
}
_UNRESOLVED = ("UsernameNotOccupiedError", "UsernameInvalidError", "PeerIdInvalidError", "UserIdInvalidError")


def classify(exc: BaseException) -> dict:
    """Исключение на запросе приглашения → вид ответа."""
    name = type(exc).__name__
    if getattr(exc, "infragram_pace_guard", False):
        return {"kind": "account", "code": "pace"}
    if name == "UserAlreadyParticipantError":
        return {"kind": "already", "code": ""}
    if name in _REFUSED:
        return {"kind": "refused", "code": _REFUSED[name]}
    if name in _ACCOUNT:
        return {"kind": "account", "code": _ACCOUNT[name]}
    if getattr(exc, "code", None) in (400, 403, 406):
        return {"kind": "refused", "code": "rejected"}
    return {"kind": "lost", "code": "network"}


def missing_code(invitee) -> str:
    """Почему Telegram не добавил: флаги ответа различают приватность и Premium."""
    if getattr(invitee, "premium_required_for_pm", False):
        return "premium_pm"
    return "premium" if getattr(invitee, "premium_would_allow_invite", False) else "privacy"


def _stamp(value) -> int | None:
    return int(value.timestamp()) if hasattr(value, "timestamp") else None


class Port:
    """Один аккаунт, один чат, один человек. Подключение держит вызывающий."""

    def __init__(self, client, account_id: int, channel: dict, person: str):
        self._client, self._account_id = client, account_id
        self._channel, self._person = channel, person
        self._peer = self._user = None

    async def _call(self, request):
        return await asyncio.wait_for(self._client(request), timeout=_TIMEOUT)

    async def _resolve(self) -> None:
        if self._peer is None:
            from services.mass_inviter_engine import _is_basic_chat, _resolve_group_entity
            ref = "@" + self._channel["username"] if self._channel["username"] else str(self._channel["id"])
            peer = await _resolve_group_entity(self._client, ref, acc_id=self._account_id)
            if _is_basic_chat(peer):
                raise LookupError("basic_chat")
            self._peer = peer
        if self._user is None:
            target = int(self._person) if self._person.isdigit() else self._person
            self._user = await asyncio.wait_for(self._client.get_entity(target), timeout=_TIMEOUT)

    def _fault(self, exc: BaseException) -> dict:
        """Сбой чтения. halt — аккаунту сейчас нельзя ничего, а не только этот вопрос."""
        name = type(exc).__name__
        if isinstance(exc, LookupError) and str(exc) == "basic_chat":
            return {"error": "basic_chat"}
        if name in _UNRESOLVED or isinstance(exc, ValueError):
            return {"error": "no_access" if self._peer is None else "unresolved"}
        code = _ACCOUNT.get(name)
        if code:
            return {"error": code, **({} if code == "no_rights" else {"halt": code})}
        return {"error": "network"}

    async def probe(self) -> dict:
        from telethon.tl.functions.channels import GetParticipantRequest
        try:
            await self._resolve()
            res = await self._call(GetParticipantRequest(channel=self._peer, participant=self._user))
        except Exception as exc:
            if type(exc).__name__ == "UserNotParticipantError":
                return {"member": False, "joined_at": None}
            return self._fault(exc)
        part = getattr(res, "participant", None)
        kind = type(part).__name__
        if part is None:
            return {"error": "network"}
        # Banned бывает и у оставшегося в чате с ограничениями: решает признак left.
        out = "Left" in kind or ("Banned" in kind and bool(getattr(part, "left", False)))
        return {"member": not out, "joined_at": None if out else _stamp(getattr(part, "date", None))}

    async def server_time(self) -> dict:
        """Часы Telegram: дату вступления сравниваем с ними, а не со своими."""
        from telethon.tl.functions.updates import GetStateRequest
        try:
            at = _stamp(getattr(await self._call(GetStateRequest()), "date", None))
        except Exception as exc:
            return self._fault(exc)
        return {"server_at": at} if at else {"error": "network"}

    async def invite(self) -> dict:
        from services.account_manager import pace_turn
        from telethon.tl.functions.channels import InviteToChannelRequest
        request = InviteToChannelRequest(channel=self._peer, users=[self._user])
        try:
            await pace_turn(self._client, request)
            res = await self._call(request)
        except Exception as exc:
            return classify(exc)
        missing = getattr(res, "missing_invitees", None) or []
        if missing:
            return {"kind": "missing", "code": missing_code(missing[0])}
        return {"kind": "accepted", "code": ""}

    async def read_log(self, since: int) -> dict:
        """Кто добавил человека, по журналу действий чата (нужны права администратора)."""
        from telethon.tl.functions.channels import GetAdminLogRequest
        from telethon.tl.types import ChannelAdminLogEventsFilter
        try:
            await self._resolve()
            me = await asyncio.wait_for(self._client.get_me(), timeout=_TIMEOUT)
            res = await self._call(GetAdminLogRequest(
                channel=self._peer, q="", max_id=0, min_id=0, limit=_LOG_PAGE,
                events_filter=ChannelAdminLogEventsFilter(join=True, invite=True), admins=None))
        except Exception as exc:
            return self._fault(exc)
        return read_events(getattr(res, "events", None) or [], me=int(me.id), person=int(self._user.id),
                           since=since, now=int(time.time()))


def read_events(events, *, me: int, person: int, since: int, now: int) -> dict:
    """Разбор страницы журнала. Источник пригоден для «молчания», только если сам
    показал хоть одно приглашение и страница достаёт до момента отправки."""
    invited_at, seen, calibrated, oldest = None, False, False, now
    for e in events:
        at, action = _stamp(getattr(e, "date", None)), getattr(e, "action", None)
        if at is None:
            continue
        oldest = min(oldest, at)
        if type(action).__name__ == "ChannelAdminLogEventActionParticipantInvite":
            calibrated = True
            who = getattr(getattr(action, "participant", None), "user_id", None)
            if who == person and at >= since:
                seen = True
                if getattr(e, "user_id", None) == me:
                    invited_at = max(invited_at or 0, at)
        elif getattr(e, "user_id", None) == person and at >= since:
            seen = True
    covers = now - since <= LOG_KEEPS_S and (len(events) < _LOG_PAGE or oldest <= since)
    return {"invited_at": invited_at, "person_seen": seen, "calibrated": calibrated, "covers": covers}
