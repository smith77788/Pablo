"""Reserve the platform bot's update transport; managed records remain visible."""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)


def token_bot_id(token: str) -> int:
    try:
        prefix, sep, _ = (token or '').partition(':')
        return int(prefix) if sep and prefix.isdecimal() else 0
    except (AttributeError, TypeError, ValueError):
        return 0


def is_platform_bot_id(bot_id, main_bot=None) -> bool:
    try:
        identity = int(bot_id)
    except (TypeError, ValueError):
        return False
    if identity <= 0:
        return False
    from config import env_text
    configured = token_bot_id(env_text("MANAGER_BOT_TOKEN"))
    try:
        runtime = int(getattr(main_bot, 'id', 0) or 0)
    except (TypeError, ValueError):
        runtime = 0
    return identity in (configured, runtime)


def is_platform_bot_token(token: str) -> bool:
    from services.token_vault import decrypt_token
    return is_platform_bot_id(token_bot_id(decrypt_token(token or '')))


def _owned_managed_hook(bot_id: int) -> str | None:
    # Only Railway's own runtime domain, never an arbitrary configured URL.
    from config import env_text
    domain = env_text("RAILWAY_PUBLIC_DOMAIN").strip().lower()
    if not domain or not domain.endswith('.up.railway.app') or any(c in domain for c in '/:@?#'):
        return None
    from services.managed_bot_webhooks import hook_url
    return hook_url(f'https://{domain}', bot_id)


async def prepare_primary_polling(pool, bot) -> bool:
    """Called exclusively within the main polling lease, never webhook mode.

    An unknown webhook is not ours to delete. A recorded managed hook at this
    exact service (including a soft-deleted managed row) can be relinquished
    while preserving pending updates. No URL/token or update body is logged.
    """
    from config import env_text
    if env_text("WEBHOOK_URL") or not is_platform_bot_id(bot.id):
        return False
    try:
        info = await bot.get_webhook_info()
        url = getattr(info, 'url', None)
        if url == '':
            return True
        expected = _owned_managed_hook(int(bot.id))
        if not expected or not isinstance(url, str) or url != expected:
            log.warning('Primary polling paused: webhook ownership not established')
            return False
        recorded = await pool.fetchval('''SELECT EXISTS(SELECT 1 FROM managed_bots
            WHERE bot_id=$1 AND COALESCE(use_webhook,FALSE))''', int(bot.id))
        if recorded is not True:
            log.warning('Primary polling paused: managed webhook receipt absent')
            return False
        # Recheck immediately; never delete a different or unknown destination.
        before = await bot.get_webhook_info()
        if getattr(before, 'url', None) != expected:
            return False
        if await bot.delete_webhook(drop_pending_updates=False) is not True:
            return False
        after = await bot.get_webhook_info()
        if getattr(after, 'url', None) != '':
            return False
        log.info('Primary polling: own managed webhook released; pending updates preserved')
        return True
    except Exception as exc:
        log.warning('Primary polling preparation unavailable (%s)', type(exc).__name__)
        return False
