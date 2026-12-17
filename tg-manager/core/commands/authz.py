"""AuthZ-стадия шины поверх `core.security.access`.

Команда о ресурсе по id из запроса не пишет свою проверку владельца:
`owns("account", "acc_id", NOT_FOUND)` берёт тип ресурса из общей таблицы
владения (`core.security.access.OWNERSHIP`). «Чужой» и «нет такого» отвечают
одинаково — по разнице ответов перебором id нельзя узнать чужие id.
"""
from __future__ import annotations

import logging
from typing import Any, Callable, Mapping

from core.commands.bus import CommandContext, CommandRejected
from core.security.access import AccessDenied, assert_resource_access

log = logging.getLogger(__name__)


def owns(resource_type: str, field: str, not_found: str,
         *, fail_closed_on_error: bool = True) -> Callable[..., Any]:
    """Авторизатор: ``payload[field]`` — ресурс ``resource_type`` владельца ``ctx.owner_id``.

    ``fail_closed_on_error`` — сбой чтения при проверке считается отказом
    («не найден»), а не пропуском: команда без доказанного владения не
    исполняется никогда.
    """

    async def _authorize(ctx: CommandContext, payload: Mapping[str, Any]) -> None:
        owner = ctx.owner_id
        if isinstance(owner, bool) or not isinstance(owner, int) or owner <= 0:
            raise CommandRejected("Нет доступа", "forbidden")
        try:
            await assert_resource_access(ctx.db, owner, resource_type, payload.get(field))
        except AccessDenied:
            raise CommandRejected(not_found, "not_found") from None
        except Exception:
            if not fail_closed_on_error:
                raise
            log.exception("authz %s: проверка владельца не прочиталась", resource_type)
            raise CommandRejected(not_found, "not_found") from None

    _authorize.resource_type = resource_type  # type: ignore[attr-defined]
    return _authorize
