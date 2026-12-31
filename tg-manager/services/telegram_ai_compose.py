"""Telegram-native preview, https://core.telegram.org/api/ai (no sending or LLM fallback)."""
from __future__ import annotations

import asyncio
import logging
import re

from services import owner_telegram_guard as owner_guard

log = logging.getLogger(__name__)

MAX_TEXT = 4096
TIMEOUT_SECONDS = 30


class ComposeError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _sdk():
    try:
        from telethon.tl.functions.aicompose import GetTonesRequest
        from telethon.tl.functions.messages import ComposeMessageWithAIRequest
        from telethon.tl.types import (
            InputAiComposeToneDefault,
            InputAiComposeToneID,
            TextWithEntities,
        )
        # Generated public constructors only; no raw TL workaround for an old SDK.
        constructors = (ComposeMessageWithAIRequest, GetTonesRequest, TextWithEntities,
                        InputAiComposeToneDefault, InputAiComposeToneID)
        if not all(isinstance(getattr(c, 'CONSTRUCTOR_ID', None), int) for c in constructors):
            raise ImportError
        return constructors
    except (ImportError, AttributeError):
        raise ComposeError('Telegram ИИ недоступен в установленной версии библиотеки Telegram.', 503) from None


async def preview(pool, owner_id: int, body: dict) -> dict:
    action = body.get('action', 'proofread')
    if action not in ('proofread', 'emojify', 'translate', 'tone', 'tones'):
        raise ComposeError('Неизвестное действие Telegram ИИ')
    text = body.get('text')
    if action != 'tones':
        if not isinstance(text, str) or not text.strip():
            raise ComposeError('Введите от 1 до 4096 символов текста')
        try:
            text_length = len(text.encode('utf-16-le')) // 2
        except UnicodeEncodeError:
            raise ComposeError('Текст содержит недопустимые символы Unicode. Исправьте черновик.') from None
        if text_length > MAX_TEXT:
            raise ComposeError('Введите от 1 до 4096 символов текста')
    language = body.get('language', '')
    if action == 'translate' and (not isinstance(language, str) or not re.fullmatch(r'[a-z]{2,3}(?:-[A-Za-z]{2,4})?', language)):
        raise ComposeError('Укажите код языка перевода, например ru или en')
    Compose, GetTones, Text, DefaultTone, IdTone = _sdk()
    try:
        async with asyncio.timeout(TIMEOUT_SECONDS):
            async with owner_guard._verified_client(pool, owner_id) as (client, _, __):
                if client is None:
                    raise ComposeError('Подключите свой личный Telegram-аккаунт в разделе «Аккаунты». Бизнес-подключения бота для Telegram ИИ недостаточно.', 409)
                tone = None
                if action in ('tones', 'tone'):
                    result = await client(GetTones(hash=0))
                    tones = []
                    for item in getattr(result, 'tones', []):
                        if isinstance(getattr(item, 'tone', None), str):
                            key, value = 'default:' + item.tone, DefaultTone(tone=item.tone)
                        elif isinstance(getattr(item, 'id', None), int) and isinstance(getattr(item, 'access_hash', None), int):
                            key, value = 'id:' + str(item.id), IdTone(id=item.id, access_hash=item.access_hash)
                        else:
                            continue
                        tones.append({'key': key, 'title': str(item.title)})
                        if key == body.get('tone'):
                            tone = value
                    if action == 'tones':
                        return {'tones': tones, 'provider': 'telegram', 'preview_only': True}
                    if tone is None:
                        raise ComposeError('Этот тон сейчас недоступен. Обновите список тонов Telegram.')
                result = await client(Compose(text=Text(text=text, entities=[]),
                    proofread=True if action == 'proofread' else None,
                    emojify=True if action == 'emojify' else None,
                    translate_to_lang=language if action == 'translate' else None, tone=tone))
                output = getattr(getattr(result, 'result_text', None), 'text', None)
                if not isinstance(output, str) or not output.strip():
                    raise ComposeError('Telegram не вернул текст предпросмотра.', 502)
                return {'text': output, 'provider': 'telegram', 'preview_only': True}
    except ComposeError:
        raise
    except owner_guard.OwnerTelegramError as exc:
        raise ComposeError(str(exc), exc.status) from None
    except TimeoutError:
        raise ComposeError('Telegram ИИ не ответил за 30 секунд. Попробуйте позже.', 504) from None
    except Exception as exc:  # noqa: BLE001 — RPC boundary; never expose Telegram credentials/errors
        name = (type(exc).__name__ + ' ' + str(getattr(exc, 'message', ''))).upper()
        if 'AICOMPOSE_FLOOD_PREMIUM' in name or 'AICOMPOSEFLOODPREMIUM' in name:
            raise ComposeError('Лимит Telegram ИИ исчерпан. Telegram предлагает Premium; повторите позже.', 429) from None
        if 'FLOOD' in name:
            seconds = getattr(exc, 'seconds', None)
            delay = f' Через {seconds} сек.' if isinstance(seconds, int) and seconds > 0 else ' Попробуйте позже.'
            raise ComposeError('Telegram ограничил частоту запросов.' + delay, 429) from None
        if 'PREMIUM' in name:
            raise ComposeError('Для этого действия Telegram требует Premium.', 403) from None
        raise ComposeError('Telegram ИИ сейчас недоступен. Проверьте подключение и попробуйте позже.', 503) from None


async def _known_peer(pool, owner_id: int, peer: int, *, vault: bool) -> bool:
    """Owner-bound existence only. Never load or decrypt a conversation body.

    The direct Vault route historically admits archived rows (even deleted).
    Unified Inbox requires a non-deleted Vault message, as get_thread does.
    Bot history must contain a role-bearing turn; an empty/malformed/non-array
    history is not itself a message. Relay ownership follows the managed bot.
    A positively verified source is enough; any otherwise inconclusive read
    must not turn into a false 404 or an external request.
    """
    vault_read = """SELECT EXISTS (
        SELECT 1 FROM vault_messages WHERE owner_id=$1 AND chat_id=$2)"""
    inbox_reads = (
        """SELECT EXISTS (
            SELECT 1 FROM inbox_messages WHERE owner_id=$1 AND peer_user_id=$2)""",
        """SELECT EXISTS (
            SELECT 1 FROM vault_messages
            WHERE owner_id=$1 AND chat_id=$2 AND NOT is_deleted)""",
        """SELECT EXISTS (
            SELECT 1 FROM bot_sales_dialogs d
            WHERE d.owner_id=$1 AND d.customer_chat_id=$2
              AND EXISTS (
                SELECT 1 FROM jsonb_array_elements(
                    CASE WHEN jsonb_typeof(d.history)='array'
                         THEN d.history ELSE '[]'::jsonb END
                ) AS turns(turn)
                WHERE jsonb_typeof(turn)='object'
                  AND turn->>'role' IN ('user','assistant')
              ))""",
        """SELECT EXISTS (
            SELECT 1 FROM relay_messages m
            JOIN relay_sessions s ON s.id=m.session_id
            JOIN managed_bots b ON b.bot_id=s.bot_id
            WHERE b.added_by=$1 AND s.user_id=$2)""",
    )
    unavailable = False
    for query in (vault_read,) if vault else inbox_reads:
        try:
            exists = await pool.fetchval(query, owner_id, peer)
        except Exception:
            # A failed source cannot supply negative proof. Do not log raw
            # driver text: it may contain private values.
            unavailable = True
            continue
        if type(exists) is not bool:
            unavailable = True
            continue
        if exists:
            return True
    if unavailable:
        raise ComposeError('Не удалось проверить доступ к диалогу. Попробуйте позже.', 503)
    return False


async def handle(request, pool, *, vault: bool):
    from services.mini_app_api import _err, _get_uid, _json_resp
    uid = _get_uid(request)
    if not uid:
        return _err('Требуется авторизация', 401)
    if request.query.get('owner_id', str(uid)) != str(uid):
        return _err('Telegram ИИ доступен только владельцу своего хранилища', 403)
    try:
        peer = int(request.match_info['chat_id' if vault else 'peer_user_id'])
        if not peer or abs(peer) > 2**63 - 1:
            raise ValueError
        body = await request.json()
        if not isinstance(body, dict):
            raise TypeError
    except (ValueError, TypeError, KeyError):
        return _err('Неверный запрос', 400)
    try:
        known = await _known_peer(pool, uid, peer, vault=vault)
    except ComposeError as exc:
        log.warning('telegram_ai_compose: dialogue scope unavailable')
        return _err(str(exc), exc.status)
    if not known:
        return _err('Диалог не найден в вашей переписке', 404)
    try:
        return _json_resp(await preview(pool, uid, body))
    except ComposeError as exc:
        return _err(str(exc), exc.status)
