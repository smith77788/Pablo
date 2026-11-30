"""Instagram: свой Direct и CRM, без смешивания идентичностей с Telegram.

Личный аккаунт ведётся вручную. Профессиональный подключается проверенным
токеном Instagram Login и получает сообщения через подписанный вебхук Meta.
Намерение отправки записывается ДО запроса: при неясном исходе автоповтора нет.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

import aiohttp

from services.token_vault import decrypt_token, encrypt_token

STAGES = ('lead', 'contact', 'proposal', 'negotiation', 'won', 'lost')
STAGE_LABELS = dict(zip(STAGES, ('Новый', 'Контакт', 'Предложение', 'Переговоры', 'Успех', 'Отказ')))
_USERNAME = re.compile(r'^[A-Za-z0-9_.]{1,30}$')
_IDENTIFIER = re.compile(r'^[0-9]{1,40}$')
_REQUEST_ID = re.compile(r'^[A-Za-z0-9_-]{8,100}$')
_WINDOW = timedelta(hours=24)


class InstagramError(Exception):
    def __init__(self, message: str, status: int = 400, *, uncertain: bool = False):
        super().__init__(message)
        self.message = message
        self.status = status
        self.uncertain = uncertain


def _now():
    return datetime.now(UTC)


def _username(value):
    if not isinstance(value, str):
        raise InstagramError('Укажите имя Instagram текстом.')
    value = value.strip().lstrip('@').lower()
    if not _USERNAME.fullmatch(value):
        raise InstagramError('Укажите имя Instagram: до 30 букв, цифр, точек и подчёркиваний.')
    return value


def _bounded(value, maximum, label):
    if not isinstance(value, str) or len(value) > maximum:
        raise InstagramError(f'{label}: допустимо до {maximum} символов.')
    if '\x00' in value or any(0xD800 <= ord(ch) <= 0xDFFF for ch in value):
        raise InstagramError(f'{label}: текст содержит недопустимые символы.')
    return value.strip()


def _tags(values):
    if not isinstance(values, list) or len(values) > 20:
        raise InstagramError('Допустимо до 20 тегов.')
    return list(dict.fromkeys(_bounded(v, 50, 'Тег') for v in values if v))


def capabilities():
    from services.instagram_campaign import campaign_recipient_limit
    from services.instagram_oauth import status_configured

    return {
        'personal': {'direct': False, 'crm': True, 'manual_only': True,
                     'reason': 'Личные аккаунты: CRM и ручное общение в Instagram. API Direct требует профессиональный аккаунт.'},
        'professional': {'direct': True, 'crm': True, 'manual_only': False,
                         'reason': 'Ответы через API в течение 24 часов после входящего сообщения. Доступ зависит от разрешений Meta.'},
        'webhook_configured': bool(os.getenv('INSTAGRAM_APP_SECRET') and os.getenv('INSTAGRAM_VERIFY_TOKEN')),
        'stages': STAGE_LABELS,
        'campaign_max_recipients': campaign_recipient_limit(),
        'oauth_configured': status_configured(),
        'outgoing_media': ['image', 'video', 'audio'],
    }


def verify_signature(body: bytes, signature: str) -> bool:
    secret = os.getenv('INSTAGRAM_APP_SECRET', '')
    if not secret or not isinstance(signature, str):
        return False
    expected = 'sha256=' + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(signature.encode(), expected.encode())


def _serialize(row):
    return {k: v.isoformat() if isinstance(v, datetime) else v for k, v in dict(row).items()}


def _account(row):
    out = _serialize(row)
    out.pop('token_enc', None)
    out['manual_only'] = out['kind'] == 'personal'
    out['profile_url'] = 'https://www.instagram.com/' + quote(out['username']) + '/'
    return out


def reply_eligibility(row, now=None):
    if row.get('status', row.get('account_status')) != 'active':
        return False, 'Аккаунт отключён. Подключите его заново.'
    if row.get('kind') != 'professional':
        return False, 'Для личного аккаунта откройте переписку в Instagram.'
    expiry = row.get('token_expires_at')
    if expiry:
        if isinstance(expiry, str):
            expiry = datetime.fromisoformat(expiry)
        if expiry.tzinfo is None:
            expiry = expiry.replace(tzinfo=UTC)
        if expiry <= (now or _now()):
            return False, 'Срок доступа Instagram истёк. Обновите доступ или подключите аккаунт заново.'
    if row.get('opted_out'):
        return False, 'Контакт исключён из отправки сообщений.'
    if not row.get('peer_id') or not row.get('last_incoming_at'):
        return False, 'Отправка доступна после входящего сообщения от этого человека.'
    at = row['last_incoming_at']
    if isinstance(at, str):
        at = datetime.fromisoformat(at)
    if at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    now = now or _now()
    if at > now + timedelta(minutes=1) or now - at >= _WINDOW:
        return False, 'Окно ответа 24 часа закрыто. Дождитесь нового входящего сообщения.'
    return True, ''


def _thread(row):
    raw = dict(row)
    out = _serialize(raw)
    out.pop('token_enc', None)
    out['can_reply'], out['reply_reason'] = reply_eligibility(raw)
    username = out.get('peer_username') or ''
    out['profile_url'] = 'https://www.instagram.com/' + quote(username) + '/' if username else ''
    return out


def _message(row):
    from services.instagram_media import decode_attachments

    out = _serialize(row)
    out['text'] = decrypt_token(out.pop('text_enc')) or ''
    out['attachments'] = decode_attachments(out.pop('media_enc', None), outgoing=out.get('direction') == 'outgoing')
    # Процесс мог прерваться между отправкой и записью ответа Meta.
    if out['status'] == 'sending' and _now() - row['created_at'] > timedelta(minutes=2):
        out['status'] = 'unknown'
        out['error'] = 'Исход отправки неизвестен. Проверьте Direct перед новым сообщением.'
    return out


async def _graph(method, path, token, *, params=None, data=None, timeout=25):
    version = os.getenv('INSTAGRAM_GRAPH_VERSION', 'v23.0')
    if not re.fullmatch(r'v[0-9]{1,2}\.0', version):
        raise InstagramError('Не настроена версия Instagram API.', 503)
    url = f'https://graph.instagram.com/{version}/{path}'
    try:
        async with (
            aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session,
            session.request(method, url, params=params, json=data,
                            headers={'Authorization': 'Bearer ' + token},
                            allow_redirects=False) as response,
        ):
            if response.status >= 500:
                raise InstagramError('Instagram временно недоступен. Проверьте результат в Direct.', 502, uncertain=True)
            try:
                result = await response.json()
            except (ValueError, aiohttp.ContentTypeError):
                raise InstagramError('Instagram вернул неизвестный ответ. Проверьте результат в Direct.', 502, uncertain=True) from None
            if response.status >= 400 or not isinstance(result, dict) or result.get('error'):
                code = (result.get('error') or {}).get('code') if isinstance(result, dict) else None
                if code in (190, 102):
                    raise InstagramError('Доступ Instagram истёк. Подключите аккаунт заново.', 401)
                if response.status == 429 or code in (4, 17, 32, 613, 80006):
                    raise InstagramError('Instagram ограничил частоту запросов. Повторите позже.', 429)
                if response.status in (401, 403) or code in (10, 200):
                    raise InstagramError('Нет разрешения Instagram на сообщения. Проверьте доступ приложения.', 403)
                raise InstagramError('Instagram отклонил запрос. Проверьте разрешения приложения и доступ к сообщениям.', 409)
            return result
    except (TimeoutError, aiohttp.ClientError):
        raise InstagramError('Связь с Instagram прервалась. Проверьте результат в Direct перед повтором.', 502, uncertain=True) from None


async def list_accounts(pool, owner_id):
    rows = await pool.fetch('SELECT * FROM instagram_accounts WHERE owner_id=$1 ORDER BY id', int(owner_id))
    return [_account(r) for r in rows]


async def _clear_token_metadata(conn, row):
    """Ручная замена токена снимает сведения о сроке ПРЕЖНЕГО OAuth-токена."""
    fields = ('token_issued_at', 'token_expires_at', 'token_refreshed_at')
    # Старые схемы в регресс-тестах не знают OAuth; штатная миграция добавляет
    # поля до запуска интерфейса. Срок неизвестного ручного токена не выдумываем.
    if 'token_expires_at' not in row or not any(row.get(k) for k in fields):
        return row
    await conn.execute('''UPDATE instagram_accounts SET token_issued_at=NULL,
        token_expires_at=NULL,token_refreshed_at=NULL WHERE owner_id=$1 AND id=$2''',
                       row['owner_id'], row['id'])
    return {**dict(row), **dict.fromkeys(fields)}


async def connect_account(pool, owner_id, kind, username='', token=None):
    if kind not in ('personal', 'professional'):
        raise InstagramError('Выберите личный или профессиональный аккаунт.')
    instagram_id = None
    token_enc = None
    if kind == 'professional':
        token = _bounded(token, 4096, 'Токен доступа')
        if not token:
            raise InstagramError('Укажите токен Instagram с доступом к сообщениям.')
        if any(not 33 <= ord(ch) <= 126 for ch in token):
            raise InstagramError('Токен Instagram содержит недопустимые символы. Скопируйте его без пробелов и переносов.')
        profile = await _graph('GET', 'me', token, params={'fields': 'user_id,username'})
        instagram_id = str(profile.get('user_id') or profile.get('id') or '')
        if not _IDENTIFIER.fullmatch(instagram_id) or not profile.get('username'):
            raise InstagramError('Не удалось проверить владельца токена Instagram.', 409)
        verified_username = _username(profile['username'])
        if username and _username(username) != verified_username:
            raise InstagramError('Токен принадлежит другому аккаунту Instagram.', 409)
        username = verified_username
        subscribed = await _graph('POST', instagram_id + '/subscribed_apps', token,
                                  data={'subscribed_fields': ['messages']})
        if subscribed.get('success') is not True:
            raise InstagramError('Instagram не подтвердил подписку на сообщения.', 409)
        token_enc = encrypt_token(token)
    else:
        username = _username(username)
        if token:
            raise InstagramError('Личный аккаунт добавляется без токена: переписка доступна вручную.')
    async with pool.acquire() as conn, conn.transaction():
        # Глобальная уникальность проверенного id исключает маршрутизацию вебхука двум владельцам.
        await conn.execute('SELECT pg_advisory_xact_lock(hashtextextended($1, 0))',
                           'instagram-account:' + (instagram_id or f'{owner_id}:{username}'))
        if instagram_id:
            # Имя может перейти другому реальному аккаунту. Оно не является
            # идентичностью, но уникальный ключ имени требует сериализации.
            await conn.execute('SELECT pg_advisory_xact_lock(hashtextextended($1, 0))',
                               f'instagram-account:{owner_id}:{username}')
        if instagram_id:
            claimed = await conn.fetchrow('SELECT owner_id FROM instagram_accounts WHERE instagram_id=$1', instagram_id)
            if claimed and claimed['owner_id'] != int(owner_id):
                raise InstagramError('Этот Instagram уже подключён к другому владельцу.', 409)
        existing = await conn.fetchrow('SELECT * FROM instagram_accounts WHERE owner_id=$1 AND username=$2 FOR UPDATE', int(owner_id), username)
        if existing and existing['kind'] == 'professional' and kind == 'personal':
            raise InstagramError('Профессиональный аккаунт уже подключён. Используйте существующую карточку.', 409)
        if existing and instagram_id and existing['instagram_id'] not in (None, instagram_id):
            raise InstagramError('Это имя теперь принадлежит другому аккаунту Instagram. '
                                 'Сначала переподключите прежний аккаунт с его новым именем; '
                                 'переписка и CRM не переносятся по совпадению имени.', 409)
        if existing and instagram_id and existing['instagram_id'] is None and claimed:
            raise InstagramError('Этот Instagram уже подключён в другой карточке. '
                                 'Откройте существующий аккаунт: ручная карточка не заменяет его историю.', 409)
        if instagram_id and not existing:
            existing = await conn.fetchrow('SELECT * FROM instagram_accounts WHERE owner_id=$1 AND instagram_id=$2 FOR UPDATE', int(owner_id), instagram_id)
        if existing:
            row = await conn.fetchrow('''UPDATE instagram_accounts SET username=$3, instagram_id=$4,
                token_enc=$5,kind=$6,status='active', updated_at=now() WHERE owner_id=$1 AND id=$2 RETURNING *''',
                                      int(owner_id), existing['id'], username, instagram_id, token_enc, kind)
        else:
            row = await conn.fetchrow('''INSERT INTO instagram_accounts (owner_id,kind,username,instagram_id,token_enc)
                VALUES ($1,$2,$3,$4,$5) RETURNING *''', int(owner_id), kind, username, instagram_id, token_enc)
        row = await _clear_token_metadata(conn, row)
    return _account(row)


async def disconnect_account(pool, owner_id, account_id):
    async with pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow('''UPDATE instagram_accounts SET status='disconnected',token_enc=NULL,updated_at=now()
            WHERE owner_id=$1 AND id=$2 RETURNING *''', int(owner_id), int(account_id))
        if not row:
            raise InstagramError('Аккаунт не найден.', 404)
        row = await _clear_token_metadata(conn, row)
    return _account(row)


_THREAD_SELECT = '''SELECT t.*,a.username AS account_username,a.kind,a.status AS account_status,
    to_jsonb(a)->>'token_expires_at' AS token_expires_at
    FROM instagram_threads t JOIN instagram_accounts a ON a.id=t.account_id AND a.owner_id=t.owner_id'''


async def list_threads(pool, owner_id, account_id=None, stage=None, search='', limit=100):
    if stage is not None and stage not in STAGES:
        raise InstagramError('Неизвестный этап CRM.')
    search = _bounded(search, 100, 'Поиск')
    rows = await pool.fetch(_THREAD_SELECT + ''' WHERE t.owner_id=$1
        AND ($2::bigint IS NULL OR t.account_id=$2) AND ($3::text IS NULL OR t.stage=$3)
        AND ($4='' OR strpos(lower(t.peer_username || ' ' || t.peer_name),lower($4))>0)
        ORDER BY t.last_at DESC,t.id DESC LIMIT $5''', int(owner_id),
                            int(account_id) if account_id is not None else None, stage, search, min(max(int(limit), 1), 200))
    return [_thread(r) for r in rows]


async def get_thread(pool, owner_id, thread_id):
    row = await pool.fetchrow(_THREAD_SELECT + ' WHERE t.owner_id=$1 AND t.id=$2', int(owner_id), int(thread_id))
    if not row:
        raise InstagramError('Контакт не найден.', 404)
    return _thread(row)


async def list_messages(pool, owner_id, thread_id, limit=100, before_id=None):
    await get_thread(pool, owner_id, thread_id)
    rows = await pool.fetch('''SELECT * FROM instagram_messages WHERE owner_id=$1 AND thread_id=$2
        AND ($4::bigint IS NULL OR (created_at,id)<(
            SELECT created_at,id FROM instagram_messages
            WHERE owner_id=$1 AND thread_id=$2 AND id=$4))
        ORDER BY created_at DESC,id DESC LIMIT $3''', int(owner_id), int(thread_id), min(max(int(limit), 1), 200), before_id)
    return [_message(r) for r in reversed(rows)]


async def upsert_contact(pool, owner_id, account_id, username, name='', note='', stage='lead', tags=None):
    """Добавить контакт; существующую карточку редактируют отдельным действием CRM."""
    username = _username(username)
    name = _bounded(name, 200, 'Имя')
    note = _bounded(note, 10000, 'Заметка')
    if stage not in STAGES:
        raise InstagramError('Неизвестный этап CRM.')
    tags = _tags(tags or [])
    row = await pool.fetchrow('''INSERT INTO instagram_threads
        (owner_id,account_id,peer_username,peer_name,note,stage,tags)
        SELECT $1,id,$3,$4,$5,$6,$7 FROM instagram_accounts WHERE owner_id=$1 AND id=$2 AND status='active'
        ON CONFLICT (account_id,lower(peer_username)) WHERE peer_id IS NULL DO UPDATE
        SET peer_username=instagram_threads.peer_username
        RETURNING id''', int(owner_id), int(account_id), username, name, note, stage, tags)
    if not row:
        raise InstagramError('Аккаунт не найден или отключён.', 404)
    return await get_thread(pool, owner_id, row['id'])


async def update_contact(pool, owner_id, thread_id, stage=None, tags=None, note=None, opted_out=None):
    if stage is not None and stage not in STAGES:
        raise InstagramError('Неизвестный этап CRM.')
    if tags is not None:
        tags = _tags(tags)
    if note is not None:
        note = _bounded(note, 10000, 'Заметка')
    if opted_out is not None and not isinstance(opted_out, bool):
        raise InstagramError('Признак исключения должен быть да или нет.')
    row = await pool.fetchrow('''UPDATE instagram_threads SET stage=COALESCE($3,stage),
        tags=COALESCE($4,tags),note=COALESCE($5,note),opted_out=COALESCE($6,opted_out)
        WHERE owner_id=$1 AND id=$2 RETURNING id''', int(owner_id), int(thread_id), stage, tags, note, opted_out)
    if not row:
        raise InstagramError('Контакт не найден.', 404)
    return await get_thread(pool, owner_id, thread_id)


async def mark_read(pool, owner_id, thread_id):
    row = await pool.fetchrow('UPDATE instagram_threads SET unread=0 WHERE owner_id=$1 AND id=$2 RETURNING id',
                             int(owner_id), int(thread_id))
    if not row:
        raise InstagramError('Контакт не найден.', 404)
    return True


def _webhook_events(payload):
    from services.instagram_media import incoming_attachments

    if not isinstance(payload, dict) or payload.get('object') != 'instagram':
        return
    entries = payload.get('entry')
    if not isinstance(entries, list):
        return
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get('messaging'), list):
            continue
        for event in entry['messaging']:
            if not isinstance(event, dict):
                continue
            message = event.get('message')
            if not isinstance(message, dict) or message.get('is_deleted'):
                continue
            sender = event.get('sender') or {}
            recipient = event.get('recipient') or {}
            if not isinstance(sender, dict) or not isinstance(recipient, dict):
                continue
            account_id = str(entry.get('id') or '')
            echo = message.get('is_echo') is True
            peer_id = str(recipient.get('id') if echo else sender.get('id') or '')
            target_id = str(sender.get('id') if echo else recipient.get('id') or '')
            mid = message.get('mid')
            if not _IDENTIFIER.fullmatch(account_id) or not _IDENTIFIER.fullmatch(peer_id) or target_id != account_id:
                continue
            if not isinstance(mid, str) or not mid or len(mid) > 1024:
                continue
            try:
                timestamp = datetime.fromtimestamp(float(event['timestamp']) / 1000, UTC)
            except (KeyError, TypeError, ValueError, OverflowError, OSError):
                continue
            if timestamp > _now() + timedelta(minutes=1):
                continue
            text = message.get('text')
            if not isinstance(text, str):
                if not message.get('attachments'):
                    continue
                text = 'Вложение Instagram'
            if len(text) > 20000:
                text = text[:20000]
            media = incoming_attachments(message.get('attachments'))
            yield account_id, peer_id, mid, text, timestamp, media, echo


async def ingest_webhook(pool, payload):
    from services.instagram_media import encode_attachments

    saved = 0
    for instagram_id, peer_id, mid, text, timestamp, media, echo in _webhook_events(payload):
        profile = {}
        candidate = await pool.fetchrow('''SELECT id,owner_id,token_enc FROM instagram_accounts
            WHERE instagram_id=$1 AND kind='professional' AND status='active' ''', instagram_id)
        if not candidate:
            continue
        known = await pool.fetchval('''SELECT peer_username FROM instagram_threads
            WHERE owner_id=$1 AND account_id=$2 AND peer_id=$3''',
                                   candidate['owner_id'], candidate['id'], peer_id)
        if not known and candidate['token_enc']:
            try:
                token = decrypt_token(candidate['token_enc'])
                if token and not token.startswith('ENC:'):
                    remote = await _graph('GET', peer_id, token,
                                          params={'fields': 'name,username'}, timeout=5)
                    if isinstance(remote.get('username'), str) and _USERNAME.fullmatch(remote['username']):
                        profile['username'] = _username(remote['username'])
                    if isinstance(remote.get('name'), str):
                        profile['name'] = remote['name'][:200]
            except InstagramError:
                # Профиль может быть недоступен; само входящее всё равно сохраняем.
                pass
        async with pool.acquire() as conn, conn.transaction():
            account = await conn.fetchrow('''SELECT id,owner_id FROM instagram_accounts
                WHERE instagram_id=$1 AND kind='professional' AND status='active' FOR SHARE''', instagram_id)
            if not account:
                continue
            await conn.execute('SELECT pg_advisory_xact_lock(hashtextextended($1, 0))',
                               f'instagram-thread:{account["id"]}:{peer_id}')
            thread = await conn.fetchrow('''SELECT id FROM instagram_threads
                WHERE owner_id=$1 AND account_id=$2 AND peer_id=$3 FOR UPDATE''',
                                         account['owner_id'], account['id'], peer_id)
            if not thread and profile.get('username'):
                # Только подтверждённое Meta имя связывает ручную карточку с Direct.
                thread = await conn.fetchrow('''UPDATE instagram_threads SET peer_id=$4,
                    peer_name=CASE WHEN peer_name='' THEN $5 ELSE peer_name END
                    WHERE owner_id=$1 AND account_id=$2 AND lower(peer_username)=$3 AND peer_id IS NULL
                    RETURNING id''', account['owner_id'], account['id'], profile['username'], peer_id,
                                             profile.get('name', ''))
            if not thread:
                thread = await conn.fetchrow('''INSERT INTO instagram_threads
                    (owner_id,account_id,peer_id,last_at,peer_username,peer_name)
                    VALUES ($1,$2,$3,$4,$5,$6) RETURNING id''', account['owner_id'], account['id'],
                                             peer_id, timestamp, profile.get('username', ''), profile.get('name', ''))
            inserted = await conn.fetchrow('''INSERT INTO instagram_messages
                (owner_id,thread_id,remote_id,direction,text_enc,status,created_at)
                VALUES ($1,$2,$3,$4,$5,$6,$7) ON CONFLICT (remote_id) DO NOTHING RETURNING id''',
                account['owner_id'], thread['id'], mid, 'outgoing' if echo else 'incoming',
                encrypt_token(text), 'sent' if echo else 'received', timestamp)
            if not inserted:
                continue
            if media:
                await conn.execute('UPDATE instagram_messages SET media_enc=$3 WHERE owner_id=$1 AND id=$2',
                                   account['owner_id'], inserted['id'], encode_attachments(media))
            await conn.execute('''UPDATE instagram_threads SET last_at=GREATEST(last_at,$3),
                last_incoming_at=CASE WHEN $4 THEN last_incoming_at ELSE GREATEST(last_incoming_at,$3) END,
                unread=unread+CASE WHEN $4 THEN 0 ELSE 1 END WHERE owner_id=$1 AND id=$2''',
                               account['owner_id'], thread['id'], timestamp, echo)
            saved += 1
    return saved


async def send_reply(pool, owner_id, thread_id, text, request_id, *, attachment=None):
    from services.instagram_media import (
        decode_attachments,
        encode_attachments,
        outgoing_attachment,
    )

    text = _bounded(text, 1000, 'Сообщение')
    media = outgoing_attachment(attachment) if attachment is not None else None
    if media and text:
        raise InstagramError('Отправьте текст и вложение отдельными сообщениями.')
    if not text and not media:
        raise InstagramError('Введите сообщение.')
    if not isinstance(request_id, str) or not _REQUEST_ID.fullmatch(request_id):
        raise InstagramError('Не указан корректный ключ отправки. Обновите экран.')
    async with pool.acquire() as conn, conn.transaction():
        # Сериализация одной карточки: исключение контакта вступает в силу до следующей отправки.
        row = await conn.fetchrow('''SELECT t.*,a.kind,a.status,a.instagram_id,a.token_enc,
            to_jsonb(a)->>'token_expires_at' AS token_expires_at FROM instagram_threads t
            JOIN instagram_accounts a ON a.id=t.account_id AND a.owner_id=t.owner_id
            WHERE t.owner_id=$1 AND t.id=$2 FOR UPDATE OF t''', int(owner_id), int(thread_id))
        if not row:
            raise InstagramError('Контакт не найден.', 404)
        previous = await conn.fetchrow('SELECT * FROM instagram_messages WHERE owner_id=$1 AND request_id=$2', int(owner_id), request_id)
        if previous:
            if previous['thread_id'] != int(thread_id) or decrypt_token(previous['text_enc']) != text:
                raise InstagramError('Ключ отправки уже использован для другого сообщения.', 409)
            old_media = decode_attachments(dict(previous).get('media_enc'), outgoing=True)
            identity = [{"type": media['type'], "url": media['url'], "title": ""}] if media else []
            if old_media != identity:
                raise InstagramError('Ключ отправки уже использован для другого вложения.', 409)
            return _message(previous)
        allowed, reason = reply_eligibility(dict(row))
        if not allowed:
            raise InstagramError(reason, 409)
        token = decrypt_token(row['token_enc']) if row['token_enc'] else ''
        if not token or token.startswith('ENC:'):
            raise InstagramError('Доступ Instagram недоступен. Подключите аккаунт заново.', 409)
        if media:
            from services.security import resolve_url_is_public

            if not await resolve_url_is_public(media['url']):
                raise InstagramError('Ссылка на вложение недоступна публично. Укажите публичный HTTPS-адрес.')
        intent = await conn.fetchrow('''INSERT INTO instagram_messages
            (owner_id,thread_id,request_id,direction,text_enc,status)
            VALUES ($1,$2,$3,'outgoing',$4,'sending')
            ON CONFLICT (owner_id,request_id) DO NOTHING RETURNING *''',
                                     int(owner_id), int(thread_id), request_id, encrypt_token(text))
        if not intent:
            raise InstagramError('Это сообщение уже обрабатывается. Обновите переписку.', 409)
        if media:
            await conn.execute('UPDATE instagram_messages SET media_enc=$3 WHERE owner_id=$1 AND id=$2',
                               int(owner_id), intent['id'], encode_attachments([media]))
    try:
        message = {'attachment': {'type': media['type'], 'payload': {'url': media['url']}}} if media else {'text': text}
        result = await _graph('POST', row['instagram_id'] + '/messages', token,
                              data={'recipient': {'id': row['peer_id']}, 'message': message})
        mid = result.get('message_id')
        if not isinstance(mid, str) or not mid or len(mid) > 1024:
            raise InstagramError('Instagram не подтвердил доставку. Проверьте Direct перед повтором.', 502, uncertain=True)
    except InstagramError as exc:
        status = 'unknown' if exc.uncertain else 'failed'
        await pool.execute('UPDATE instagram_messages SET status=$3,error=$4 WHERE owner_id=$1 AND id=$2',
                           int(owner_id), intent['id'], status, exc.message)
        raise
    async with pool.acquire() as conn, conn.transaction():
        await conn.fetchval('SELECT id FROM instagram_threads WHERE owner_id=$1 AND id=$2 FOR UPDATE',
                            int(owner_id), int(thread_id))
        # Echo мог прийти раньше ответа HTTP: сохраняем намерение, убираем только его дубль.
        await conn.execute('''DELETE FROM instagram_messages WHERE owner_id=$1 AND thread_id=$2
            AND remote_id=$3 AND request_id IS NULL AND direction='outgoing' ''', int(owner_id), int(thread_id), mid)
        sent = await conn.fetchrow('''UPDATE instagram_messages SET status='sent',remote_id=$3,error=''
            WHERE owner_id=$1 AND id=$2 RETURNING *''', int(owner_id), intent['id'], mid)
        await conn.execute('UPDATE instagram_threads SET last_at=GREATEST(last_at,now()) WHERE owner_id=$1 AND id=$2',
                           int(owner_id), int(thread_id))
    return _message(sent)
