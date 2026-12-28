"""Кого из «принятых» Telegram действительно добавил именно этот запрос.

Ответ на пакетное приглашение поимённо называет только НЕдобавленных
(missing_invitees). Про остальных он молчит: человек, который уже состоял в чате,
неотличим от только что добавленного, и отчёт приписывал его себе. Отличает их
дата вступления. Поэтому после батча один раз читаем список последних участников
и сравниваем даты с временем из самого ответа Telegram: часы одни и те же.

Нет времени сервера, список скрыт или человека в нём нет — исход остаётся
«принято, вступление не проверено». Он показывается отдельно и успехом не зовётся.
Это чтение: одно на батч, без повторов, и сорвать приглашение оно не может.
"""
from __future__ import annotations

import asyncio
import logging

log = logging.getLogger(__name__)

_SKEW_S = 5          # дата вступления и дата ответа — соседние секунды
_PAGE = 200          # потолок страницы участников у Telegram
_TIMEOUT_S = 15


def _stamp(value) -> float | None:
    return value.timestamp() if hasattr(value, "timestamp") else None


class InviteProof:
    """Копит принятые запросы одного батча и один раз сверяет их с чатом."""

    def __init__(self):
        self._sent: dict[int, float] = {}

    def accepted(self, people, response) -> None:
        """people — [(ref, сущность)] одного принятого запроса."""
        at = _stamp(getattr(getattr(response, "updates", None), "date", None))
        if at is None:
            return
        missing = {getattr(m, "user_id", None) for m in getattr(response, "missing_invitees", None) or []}
        for _ref, ent in people:
            uid = int(getattr(ent, "id", 0) or 0)
            if uid and uid not in missing:
                self._sent[uid] = at

    async def settle(self, client, group, result: dict) -> dict:
        """Перенести уже состоявших из ok в already_in, непроверенных — посчитать."""
        # Остались нетронутые — Telegram остановил аккаунт: лишних запросов ему не даём.
        readable = self._sent and not result.get("untried")
        joined = await self._dates(client, group) if readable else {}
        before = sum(1 for uid, at in self._sent.items()
                     if uid in joined and joined[uid] < at - _SKEW_S)
        proven = sum(1 for uid, at in self._sent.items()
                     if uid in joined and joined[uid] >= at - _SKEW_S)
        ok = max(0, int(result["ok"]) - before)
        return {**result, "ok": ok, "already_in": int(result.get("already_in") or 0) + before,
                "unproven": max(0, ok - proven)}

    async def _dates(self, client, group) -> dict[int, float]:
        from telethon.tl.functions.channels import GetParticipantsRequest
        from telethon.tl.types import ChannelParticipantsRecent
        try:
            page = await asyncio.wait_for(client(GetParticipantsRequest(
                channel=group, filter=ChannelParticipantsRecent(), offset=0, limit=_PAGE, hash=0)),
                timeout=_TIMEOUT_S)
        except Exception as exc:
            log.info("invite: список участников не прочитан (%s) — вступления не проверены",
                     type(exc).__name__)
            return {}
        out = {}
        for p in getattr(page, "participants", None) or []:
            at, uid = _stamp(getattr(p, "date", None)), getattr(p, "user_id", None)
            if at is not None and uid is not None:
                out[int(uid)] = at
        return out
