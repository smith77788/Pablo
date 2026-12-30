"""Telegram-native preview, https://core.telegram.org/api/ai (no sending or LLM fallback)."""
from __future__ import annotations

import asyncio
import re

from services import owner_telegram_guard as owner_guard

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
    if vault:
        known = await pool.fetchval('SELECT 1 FROM vault_messages WHERE owner_id=$1 AND chat_id=$2 LIMIT 1', uid, peer)
    else:
        from services import unified_inbox
        try:
            known = (await unified_inbox.get_thread(pool, uid, peer, limit=1)).get('messages')
        except unified_inbox.ThreadReadUnavailable:
            return _err('Не удалось проверить переписку. Повторите позже.', 503)
    if not known:
        return _err('Диалог не найден в вашей переписке', 404)
    try:
        return _json_resp(await preview(pool, uid, body))
    except ComposeError as exc:
        return _err(str(exc), exc.status)
