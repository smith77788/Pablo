"""Notification preference failure policy shared with the delivery facade."""


async def for_delivery(pool, user_id, read_settings, log, *, feed_only):
    """A best-effort feed notice is not needed when settings cannot be read."""
    try:
        return await read_settings(pool, user_id)
    except Exception:
        if feed_only:
            raise
        # Retain the existing fallback for normal notifications. In particular
        # don't silently lose the only report of a completed operation.
        log.debug("notify_if_enabled: настройки не прочитаны user=%s", user_id,
                  exc_info=True)
        return {}
