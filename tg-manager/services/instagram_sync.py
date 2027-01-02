"""Ограниченный импорт истории Direct из официального Conversations API Meta.

Курсор и необработанные id страницы сохраняются вместе с каждым результатом.
В Meta выполняются только GET. У 20 последних сообщений можно получить детали;
ошибка чтения старого сообщения НЕ означает подтверждённое удаление.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import time
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

from services import instagram as ig
from services.token_vault import decrypt_token, encrypt_token

from services import outcome_codes as _outcomes

NOTICE = ('Meta отдаёт подробности только 20 последних сообщений каждого диалога. '
          'Старые запросы без активности более 30 дней могут отсутствовать. '
          'История не помечается непрочитанной; даты сообщений сохраняются.')
_COUNTERS = ('imported', 'existing', 'skipped', 'errors')
_MIN_REQUEST_INTERVAL = 0.55


def _limit(name, default, maximum):
    value = os.getenv(name, str(default))
    if not re.fullmatch(r'[1-9][0-9]?', value):
        return default
    return min(int(value), maximum)


def sync_limits():
    return {'conversations': _limit('INSTAGRAM_SYNC_CONVERSATIONS_PER_RUN', 5, 5),
            'messages': _limit('INSTAGRAM_SYNC_MESSAGES_PER_CONVERSATION', 20, 20),
            'seconds': _limit('INSTAGRAM_SYNC_SECONDS_PER_RUN', 60, 60)}


def _id(value):
    if (not isinstance(value, str) or not 1 <= len(value) <= 1024
            or any(ord(c) < 33 or ord(c) > 126 for c in value)):
        raise ig.InstagramError('Instagram вернул неверный идентификатор истории.', 502)
    return value


def _numeric_id(value):
    return isinstance(value, str) and bool(re.fullmatch(r'[0-9]{1,40}', value))


def _timestamp(value):
    try:
        if isinstance(value, str) and not value.isdigit():
            at = datetime.fromisoformat(value)
        elif isinstance(value, (int, float, str)) and not isinstance(value, bool):
            at = datetime.fromtimestamp(float(value), UTC)
        else:
            return None
        if at.tzinfo is None or at > datetime.now(UTC) + timedelta(minutes=1):
            return None
        return at.astimezone(UTC)
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def _peer(participants, own_id):
    data = participants.get('data') if isinstance(participants, dict) else None
    if not isinstance(data, list) or len(data) != 2 or any(not isinstance(item, dict) for item in data):
        raise ig.InstagramError('Не удалось подтвердить участников диалога Instagram.', 409)
    ids = [item.get('id') for item in data]
    if own_id not in ids or any(not _numeric_id(value) for value in ids) or len(set(ids)) != 2:
        raise ig.InstagramError('Диалог Instagram не принадлежит подключённому аккаунту.', 409)
    peer = next(item for item in data if item['id'] != own_id)
    username = peer.get('username')
    name = peer.get('name')
    return {'id': peer['id'], 'username': username.lower() if isinstance(username, str)
            and re.fullmatch(r'[A-Za-z0-9_.]{1,30}', username) else '',
            'name': name[:200] if isinstance(name, str) else ''}


def _history_message(value, expected_id, own_id, peer_id):
    if not isinstance(value, dict) or value.get('id') != expected_id or value.get('is_deleted'):
        return None
    sender, recipients = value.get('from'), value.get('to')
    recipients = recipients.get('data') if isinstance(recipients, dict) else None
    if not isinstance(sender, dict) or not isinstance(recipients, list) or len(recipients) != 1:
        return None
    recipient = recipients[0]
    if not isinstance(recipient, dict):
        return None
    pair = (sender.get('id'), recipient.get('id'))
    if pair not in ((peer_id, own_id), (own_id, peer_id)):
        return None
    at = _timestamp(value.get('created_time'))
    if at is None:
        return None
    text = value.get('message', '')
    if not isinstance(text, str) or len(text) > 20000:
        return None
    media = _history_media(value.get('attachments'))
    return {'id': expected_id, 'text': text or ('Вложение Instagram' if media else 'Сообщение Instagram без доступного текста'),
            'at': at, 'direction': 'incoming' if pair[0] == peer_id else 'outgoing', 'media': media}


def _history_media(attachments):
    from services.instagram_media import safe_media_url

    data = attachments.get('data') if isinstance(attachments, dict) else None
    if not isinstance(data, list):
        return []
    out = []
    for item in data[:10]:
        if not isinstance(item, dict):
            continue
        for key, kind in (('image_data', 'image'), ('video_data', 'video')):
            value = item.get(key)
            if isinstance(value, dict):
                url = safe_media_url(value.get('url'))
                if url:
                    out.append({'type': kind, 'url': url, 'title': ''})
                    break
        else:
            url = safe_media_url(item.get('file_url'))
            if url:
                out.append({'type': 'file', 'url': url, 'title': ''})
    return out


def _page_cursor(result):
    paging = result.get('paging')
    if not isinstance(paging, dict) or not paging.get('next'):
        return None
    cursors = paging.get('cursors')
    after = cursors.get('after') if isinstance(cursors, dict) else None
    if (not isinstance(after, str) or not after or len(after) > 4096
            or any(ord(c) < 33 or ord(c) > 126 for c in after)):
        raise ig.InstagramError('Instagram не подтвердил курсор следующей страницы.', 502)
    # Никогда не обращаемся по paging.next: он может содержать токен или чужой хост.
    return after


def _encode(state):
    return encrypt_token(json.dumps(state, ensure_ascii=False, separators=(',', ':')))


def _decode(value):
    try:
        state = json.loads(decrypt_token(value))
    except (ValueError, TypeError):
        raise ig.InstagramError('Не удалось прочитать продолжение истории. Обратитесь к администратору.', 409) from None
    if (not isinstance(state, dict) or state.get('v') != 1 or not isinstance(state.get('pending'), list)
            or len(state['pending']) > 100):
        raise ig.InstagramError('Продолжение истории повреждено. Обратитесь к администратору.', 409)
    return state


async def _account(pool, owner_id, account_id):
    row = await pool.fetchrow('SELECT * FROM instagram_accounts WHERE owner_id=$1 AND id=$2', int(owner_id), int(account_id))
    if not row:
        raise ig.InstagramError('Аккаунт Instagram не найден.', 404)
    if row['kind'] != 'professional' or row['status'] != 'active' or not row['token_enc']:
        raise ig.InstagramError('История доступна только подключённому профессиональному аккаунту.', 409)
    raw = dict(row)
    expires = raw.get('token_expires_at')
    if expires and expires <= datetime.now(UTC):
        raise ig.InstagramError('Доступ Instagram истёк. Подключите аккаунт заново.', 409)
    token = decrypt_token(row['token_enc'])
    if not token or token.startswith('ENC:') or not _numeric_id(row['instagram_id']):
        raise ig.InstagramError('Не удалось прочитать доступ Instagram. Подключите аккаунт заново.', 409)
    return raw, token


async def submit_sync(pool, owner_id, account_id, request_id):
    from services import operation_bus

    if type(account_id) is not int or not 0 < account_id < 2**63:
        raise ig.InstagramError('Не указан аккаунт синхронизации.')
    if not isinstance(request_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{8,128}', request_id):
        raise ig.InstagramError('Не удалось определить запрос: обновите экран.')
    await _account(pool, owner_id, account_id)
    # Сериализация submit выполняется внутри operation_bus на его соединении.
    # Здесь нельзя держать ещё одно соединение: pool размером 1 заблокируется.
    return await operation_bus.submit(pool, owner_id, 'instagram_sync',
                                      {'account_id': account_id, 'request_id': request_id},
                                      total_items=0, dedup_window_sec=2,
                                      label='Синхронизация истории Instagram')


async def find_submitted_sync(conn, owner_id, params):
    """Вызывается operation_bus внутри его транзакции и на его conn."""
    from services.op_status import IN_FLIGHT

    account_id, request_id = params['account_id'], params['request_id']
    await _account(conn, owner_id, account_id)
    await conn.execute('SELECT pg_advisory_xact_lock(hashtextextended($1,0))',
                       f'instagram-sync-submit:{owner_id}')
    alias = await conn.fetchrow('''SELECT account_id,op_id FROM instagram_sync_requests
        WHERE owner_id=$1 AND request_id=$2''', int(owner_id), request_id)
    if alias:
        if alias['account_id'] != account_id:
            raise ValueError('Ключ синхронизации уже использован для другого аккаунта.')
        return alias['op_id']
    previous = await conn.fetchrow('''SELECT id,params->>'account_id' AS account_id FROM operation_queue
        WHERE owner_id=$1 AND op_type='instagram_sync' AND params->>'request_id'=$2
        ORDER BY id LIMIT 1''', int(owner_id), request_id)
    if previous:
        if previous['account_id'] != str(account_id):
            raise ValueError('Ключ синхронизации уже использован для другого аккаунта.')
        return previous['id']
    active = await conn.fetchval('''SELECT id FROM operation_queue WHERE owner_id=$1
        AND op_type='instagram_sync' AND params->>'account_id'=$2
        AND status=ANY($3::text[]) ORDER BY id LIMIT 1''', int(owner_id), str(account_id), sorted(IN_FLIGHT))
    if active:
        await conn.execute('''INSERT INTO instagram_sync_requests(owner_id,request_id,account_id,op_id)
            VALUES($1,$2,$3,$4)''', int(owner_id), request_id, account_id, active)
    return active


async def record_submitted_sync(conn, owner_id, params, op_id):
    """Сохранить durable alias до commit той же транзакции шины."""
    await conn.execute('''INSERT INTO instagram_sync_requests(owner_id,request_id,account_id,op_id)
        VALUES($1,$2,$3,$4) ON CONFLICT(owner_id,request_id) DO NOTHING''',
        int(owner_id), params['request_id'], params['account_id'], int(op_id))


def _effective_status(op_status, run_status):
    # Очередь знает об остановке/повторе и аварийном исходе, даже если task
    # сняли между checkpoints и run остался running. У done сохраняем более
    # точный итог импортера, пока общий worker ещё доводит своё завершение.
    if op_status and op_status != 'done':
        return op_status
    return run_status if run_status in ('done', 'partial', 'failed') else op_status or run_status


async def sync_status(pool, owner_id, account_id, op_id=None):
    await _account(pool, owner_id, account_id)
    row = await pool.fetchrow('''SELECT s.*,r.status,r.imported,r.existing,r.skipped,r.errors
        FROM instagram_sync_state s LEFT JOIN instagram_sync_runs r
        ON r.op_id=s.last_op_id AND r.owner_id=s.owner_id AND r.account_id=s.account_id
        WHERE s.owner_id=$1 AND s.account_id=$2''', int(owner_id), int(account_id))
    from services.op_status import IN_FLIGHT

    operation = await pool.fetchrow('''SELECT id,status FROM operation_queue WHERE owner_id=$1
        AND op_type='instagram_sync' AND params->>'account_id'=$2
        AND ($3::bigint IS NULL OR id=$3) ORDER BY id DESC LIMIT 1''',
                                    int(owner_id), str(account_id), op_id)
    active = bool(operation and operation['status'] in IN_FLIGHT)
    if operation and (not row or operation['id'] != row['last_op_id']):
        run = await pool.fetchrow('''SELECT * FROM instagram_sync_runs
            WHERE owner_id=$1 AND account_id=$2 AND op_id=$3''',
            int(owner_id), int(account_id), operation['id'])
    else:
        run = row
    counts = {key: (run[key] or 0) if run else 0 for key in _COUNTERS}
    op_status = operation['status'] if operation else None
    run_status = run['status'] if run else None
    if not row:
        return {'account_id': int(account_id), 'has_more': False, 'finished_cycle': False,
                'last_sync_at': None, 'op_id': operation['id'] if operation else None,
                'status': _effective_status(op_status, run_status), 'op_status': op_status, 'active': active,
                'counts': counts, 'notice': NOTICE, 'limits': sync_limits()}
    return {'account_id': int(account_id), 'has_more': not row['finished_cycle'],
            'finished_cycle': row['finished_cycle'],
            'last_sync_at': row['last_sync_at'].isoformat() if row['last_sync_at'] else None,
            'op_id': operation['id'] if operation else row['last_op_id'],
            'status': _effective_status(op_status, run_status), 'op_status': op_status, 'active': active,
            'counts': counts, 'notice': NOTICE, 'limits': sync_limits()}


async def _save(conn, owner_id, account_id, op_id, state, *, counts=None, conversations=0, complete=False):
    await conn.execute('''UPDATE instagram_sync_state SET cursor_enc=$3,finished_cycle=$4,
        last_op_id=$5,last_sync_at=CASE WHEN $4 THEN now() ELSE last_sync_at END,updated_at=now()
        WHERE owner_id=$1 AND account_id=$2''', int(owner_id), int(account_id), _encode(state), complete, int(op_id))
    counts = counts or dict.fromkeys(_COUNTERS, 0)
    await conn.execute('''UPDATE instagram_sync_runs SET imported=imported+$4,existing=existing+$5,
        skipped=skipped+$6,errors=errors+$7,conversations=conversations+$8,updated_at=now()
        WHERE owner_id=$1 AND account_id=$2 AND op_id=$3''', int(owner_id), int(account_id), int(op_id),
                       counts.get('imported', 0), counts.get('existing', 0), counts.get('skipped', 0),
                       counts.get('errors', 0), conversations)
    await conn.execute('''UPDATE operation_queue SET done_items=r.imported+r.existing+r.skipped+r.errors,
        total_items=GREATEST(total_items,r.imported+r.existing+r.skipped+r.errors)
        FROM instagram_sync_runs r WHERE operation_queue.owner_id=$1 AND operation_queue.id=$2
        AND r.owner_id=$1 AND r.op_id=$2''', int(owner_id), int(op_id))


async def _finish(pool, owner_id, account_id, op_id, status, reason=''):
    row = await pool.fetchrow('''SELECT * FROM instagram_sync_runs
        WHERE owner_id=$1 AND account_id=$2 AND op_id=$3''', int(owner_id), int(account_id), int(op_id))
    counts = {key: row[key] for key in _COUNTERS}
    if not reason and row['status'] not in ('running', 'paused'):
        return {'status': row['status'], 'ok': counts['imported'] + counts['existing'] + counts['skipped'],
                'failed': counts['errors'], **counts, 'summary': row['summary'], 'notice': NOTICE}
    if status == 'done' and counts['errors']:
        status = 'partial'
    summary = (f"Instagram: импортировано {counts['imported']}, уже было {counts['existing']}, "
               f"пропущено {counts['skipped']}, ошибок {counts['errors']}")
    if reason:
        summary += '; ' + reason
    await pool.execute('''UPDATE instagram_sync_runs SET status=$4,summary=$5,updated_at=now()
        WHERE owner_id=$1 AND account_id=$2 AND op_id=$3''', int(owner_id), int(account_id), int(op_id), status, summary)
    return {'status': status, 'ok': counts['imported'] + counts['existing'] + counts['skipped'], 'failed': counts['errors'],
            **counts, 'summary': summary, 'notice': NOTICE}


async def _journal(conn, owner_id, op_id, run, identity, result, note):
    status = 'error' if result == 'errors' else 'ok' if result == 'imported' else 'skip'
    await conn.execute('''INSERT INTO operation_log(op_id,step_num,target,status,message,outcome)
        SELECT $1,$2,$3,$4,$5,$7 FROM operation_queue WHERE id=$1 AND owner_id=$6''',
        int(op_id), sum(run[key] for key in _COUNTERS) + 1,
        'instagram-sync:' + hashlib.sha256(identity.encode()).hexdigest(),
        status, note, int(owner_id), _outcomes.infer(status, note))


async def _record_history(conn, owner_id, account_id, peer, message):
    """Тот же порядок блокировок, что у webhook: account → peer → thread.

    История никогда не изменяет unread и CRM-поля. Окно ответа использует
    исходную дату проверенного incoming, а не дату запуска синхронизации.
    """
    from services.instagram_media import encode_attachments

    await conn.fetchval('''SELECT id FROM instagram_accounts WHERE owner_id=$1 AND id=$2 FOR SHARE''',
                        int(owner_id), int(account_id))
    await _account(conn, owner_id, account_id)
    await conn.execute('SELECT pg_advisory_xact_lock(hashtextextended($1,0))',
                       f'instagram-thread:{account_id}:{peer["id"]}')
    exists = await conn.fetchrow('SELECT m.owner_id,m.thread_id,t.account_id,t.peer_id FROM instagram_messages m JOIN instagram_threads t ON t.owner_id=m.owner_id AND t.id=m.thread_id WHERE m.remote_id=$1', message['id'])
    if exists:
        # Глобальный mid другого tenant не даёт повода связать его с нашим CRM.
        return 'existing' if (exists['owner_id'] == int(owner_id) and exists['account_id'] == int(account_id) and exists['peer_id'] == peer['id']) else 'skipped'
    thread = await conn.fetchrow('''SELECT id FROM instagram_threads
        WHERE owner_id=$1 AND account_id=$2 AND peer_id=$3 FOR UPDATE''',
                                int(owner_id), int(account_id), peer['id'])
    if not thread and peer['username']:
        thread = await conn.fetchrow('''UPDATE instagram_threads SET peer_id=$4
            WHERE owner_id=$1 AND account_id=$2 AND lower(peer_username)=$3 AND peer_id IS NULL
            RETURNING id''', int(owner_id), int(account_id), peer['username'], peer['id'])
    if not thread:
        thread = await conn.fetchrow('''INSERT INTO instagram_threads
            (owner_id,account_id,peer_id,peer_username,peer_name,last_at)
            VALUES ($1,$2,$3,$4,$5,$6) RETURNING id''', int(owner_id), int(account_id),
                                    peer['id'], peer['username'], peer['name'], message['at'])
    if message['direction'] == 'outgoing' and await conn.fetchval('''SELECT EXISTS(
        SELECT 1 FROM instagram_messages WHERE owner_id=$1 AND thread_id=$2
        AND direction='outgoing' AND remote_id IS NULL AND status IN ('sending','unknown'))''',
                                                               int(owner_id), thread['id']):
        # Нельзя сопоставлять по тексту/дате или угадывать mid незавершённой отправки.
        # Не подтверждаем намерение эвристикой; пропускаем только этот mid.
        return 'errors'
    inserted = await conn.fetchval('''INSERT INTO instagram_messages
        (owner_id,thread_id,remote_id,direction,text_enc,status,created_at,media_enc)
        VALUES ($1,$2,$3,$4,$5,$6,$7,$8) ON CONFLICT (remote_id) DO NOTHING RETURNING id''',
        int(owner_id), thread['id'], message['id'], message['direction'], encrypt_token(message['text']),
        'received' if message['direction'] == 'incoming' else 'sent', message['at'],
        encode_attachments(message['media']) if message['media'] else None)
    if not inserted:
        collision = await conn.fetchrow('''SELECT m.owner_id,t.account_id,t.peer_id
            FROM instagram_messages m JOIN instagram_threads t
            ON t.owner_id=m.owner_id AND t.id=m.thread_id WHERE m.remote_id=$1''', message['id'])
        return 'existing' if (collision and collision['owner_id'] == int(owner_id)
                              and collision['account_id'] == int(account_id)
                              and collision['peer_id'] == peer['id']) else 'skipped'
    await conn.execute('''UPDATE instagram_threads SET last_at=GREATEST(last_at,$3),
        last_incoming_at=CASE WHEN $4 THEN GREATEST(last_incoming_at,$3) ELSE last_incoming_at END
        WHERE owner_id=$1 AND id=$2''', int(owner_id), thread['id'], message['at'], message['direction'] == 'incoming')
    return 'imported'


class _Stopped(Exception):
    def __init__(self, status):
        self.status = status


async def _gate(conn, op_worker, owner_id, op_id):
    from services import op_status

    # Общий gate используется также для удалённой операции. Дополнительно читаем
    # pause_requested без кэша; тот же conn исключает голодание пула при lease.
    if await op_worker._is_cancelled(conn, op_id):
        raise _Stopped('cancelled')
    row = await conn.fetchrow('SELECT status,pause_requested FROM operation_queue WHERE owner_id=$1 AND id=$2',
                              int(owner_id), int(op_id))
    if op_status.stop_requested(row) or row['status'] not in ('pending', 'running', 'paused'):
        raise _Stopped('cancelled')
    if row['pause_requested'] or row['status'] == 'paused':
        raise _Stopped('paused')
    if getattr(op_worker, '_shutting_down', False):
        raise _Stopped('partial')


async def _write_gate(conn, owner_id, account_id, account, op_worker, op_id):
    """Под account lock ответ прежнего подключения не меняет checkpoint/историю."""
    locked = await conn.fetchrow('''SELECT * FROM instagram_accounts
        WHERE owner_id=$1 AND id=$2 FOR SHARE''', int(owner_id), int(account_id))
    await _gate(conn, op_worker, owner_id, op_id)
    if (not locked or locked['token_enc'] != account['token_enc']
            or locked['instagram_id'] != account['instagram_id']):
        raise ig.InstagramError('Подключение Instagram изменилось. Повторите синхронизацию.', 409)
    await _account(conn, owner_id, account_id)


async def execute_sync(pool, bot, op_id, owner_id, params):
    from services import op_worker

    account_id = params.get('account_id')
    if type(account_id) is not int or not 0 < account_id < 2**63:
        raise ig.InstagramError('Не указан аккаунт синхронизации.')
    # Неблокирующая межпроцессная аренда на всё чтение/запись. Все SQL ниже
    # идут через ЭТО соединение. При его потере lease и executor умирают вместе.
    async with pool.acquire() as conn:
        key = f'instagram-sync:{owner_id}:{account_id}'
        if not await conn.fetchval('SELECT pg_try_advisory_lock(hashtextextended($1,0))', key):
            return {'status': 'blocked', 'ok': 0, 'failed': 0,
                    'summary': 'История этого аккаунта уже синхронизируется.'}
        try:
            return await _execute_locked(conn, op_id, owner_id, account_id, op_worker)
        finally:
            await conn.execute('SELECT pg_advisory_unlock(hashtextextended($1,0))', key)


async def _execute_locked(conn, op_id, owner_id, account_id, op_worker):
    operation = await conn.fetchrow('''SELECT id FROM operation_queue WHERE id=$1 AND owner_id=$2
        AND op_type='instagram_sync' AND params->>'account_id'=$3''',
        int(op_id), int(owner_id), str(account_id))
    if not operation:
        raise ig.InstagramError('Операция синхронизации не найдена.', 404)
    account, _ = await _account(conn, owner_id, account_id)
    previous = await conn.fetchrow('''SELECT * FROM instagram_sync_runs
        WHERE owner_id=$1 AND account_id=$2 AND op_id=$3''', int(owner_id), int(account_id), int(op_id))
    if previous and previous['status'] not in ('running', 'paused'):
        return await _finish(conn, owner_id, account_id, op_id, previous['status'])
    async with conn.transaction():
        await conn.execute('''INSERT INTO instagram_sync_runs(op_id,owner_id,account_id)
            VALUES ($1,$2,$3) ON CONFLICT(op_id) DO UPDATE SET status='running' ''',
                           int(op_id), int(owner_id), int(account_id))
        empty = {'v': 1, 'instagram_id': account['instagram_id'], 'after': None, 'pending': [], 'next_after': None}
        await conn.execute('''INSERT INTO instagram_sync_state(owner_id,account_id,cursor_enc)
            VALUES ($1,$2,$3) ON CONFLICT(owner_id,account_id) DO NOTHING''',
                           int(owner_id), int(account_id), _encode(empty))
        current = await conn.fetchrow('''SELECT * FROM instagram_sync_state
            WHERE owner_id=$1 AND account_id=$2 FOR UPDATE''', int(owner_id), int(account_id))
        state = _decode(current['cursor_enc'])
        if state.get('instagram_id') != account['instagram_id']:
            raise ig.InstagramError('Подключение Instagram изменилось. Обратитесь к администратору.', 409)
        if current['finished_cycle'] and current['last_op_id'] == op_id:
            return await _finish(conn, owner_id, account_id, op_id, 'done', 'доступная история проверена')
        if current['finished_cycle'] and not previous:
            state = empty
        await _save(conn, owner_id, account_id, op_id, state)
    limits, started, last_get = sync_limits(), time.monotonic(), 0.0

    async def graph(path, params):
        nonlocal last_get
        await _gate(conn, op_worker, owner_id, op_id)
        remaining = limits['seconds'] - (time.monotonic() - started)
        wait = max(0.0, _MIN_REQUEST_INTERVAL - (time.monotonic() - last_get))
        if remaining <= wait:
            raise TimeoutError
        if wait:
            await asyncio.sleep(wait)
        await _gate(conn, op_worker, owner_id, op_id)
        current_account, token = await _account(conn, owner_id, account_id)
        if (current_account['instagram_id'] != account['instagram_id']
                or current_account['token_enc'] != account['token_enc']):
            raise ig.InstagramError('Подключение Instagram изменилось.', 409)
        last_get = time.monotonic()
        async with asyncio.timeout(max(0.01, limits['seconds'] - (last_get - started))):
            return await ig._graph('GET', path, token, params=params, timeout=min(25, remaining))

    try:
        async with asyncio.timeout(limits['seconds']):
            while True:
                await _gate(conn, op_worker, owner_id, op_id)
                run = await conn.fetchrow('''SELECT * FROM instagram_sync_runs
                    WHERE owner_id=$1 AND account_id=$2 AND op_id=$3''', int(owner_id), int(account_id), int(op_id))
                if run['conversations'] >= limits['conversations'] or time.monotonic() - started >= limits['seconds']:
                    return await _finish(conn, owner_id, account_id, op_id, 'done', 'есть продолжение истории')
                if not state['pending']:
                    query = {'platform': 'instagram', 'limit': str(limits['conversations']), 'fields': 'id'}
                    if state.get('after'):
                        query['after'] = state['after']
                    page = await graph(account['instagram_id'] + '/conversations', query)
                    if not isinstance(page.get('data'), list) or len(page['data']) > limits['conversations']:
                        raise ig.InstagramError('Instagram не подтвердил страницу диалогов.', 502)
                    pending = []
                    for item in page['data']:
                        cid = _id(item.get('id') if isinstance(item, dict) else None)
                        if cid not in {entry['id'] for entry in pending}:
                            pending.append({'id': cid, 'peer': None, 'messages': None})
                    next_after = _page_cursor(page)
                    if next_after and (not pending or next_after == state.get('after')):
                        raise ig.InstagramError('Instagram вернул повторяющуюся страницу. Повторите позже.', 502)
                    state['pending'], state['next_after'] = pending, next_after
                    async with conn.transaction():
                        await _write_gate(conn, owner_id, account_id, account, op_worker, op_id)
                        await _save(conn, owner_id, account_id, op_id, state, complete=not pending)
                    if not pending:
                        return await _finish(conn, owner_id, account_id, op_id, 'done', 'доступная история проверена')
                head = state['pending'][0]
                if head['messages'] is None:
                    try:
                        info = await graph(quote(head['id'], safe=''),
                            {'fields': f"id,participants,messages.limit({limits['messages']}){{id}}"})
                        if info.get('id') != head['id']:
                            raise ig.InstagramError('Instagram не подтвердил идентификатор диалога.', 502)
                        peer = _peer(info.get('participants'), account['instagram_id'])
                        edge = info.get('messages')
                        rows = edge.get('data') if isinstance(edge, dict) else None
                        if not isinstance(rows, list) or len(rows) > limits['messages']:
                            raise ig.InstagramError('Instagram не подтвердил список сообщений.', 502)
                        messages = list(dict.fromkeys(_id(row.get('id') if isinstance(row, dict) else None) for row in rows))
                    except ig.InstagramError as exc:
                        if exc.status not in (404, 409):
                            raise
                        next_state = json.loads(json.dumps(state))
                        next_state['pending'].pop(0)
                        complete = not next_state['pending'] and not next_state['next_after']
                        if not next_state['pending']:
                            next_state['after'] = next_state['next_after']
                        async with conn.transaction():
                            await _write_gate(conn, owner_id, account_id, account, op_worker, op_id)
                            await _save(conn, owner_id, account_id, op_id, next_state,
                                        counts={'errors': 1}, conversations=1, complete=complete)
                            await _journal(conn, owner_id, op_id, run, head['id'], 'errors',
                                           'Диалог недоступен или его участники не подтверждены')
                        state = next_state
                        if complete:
                            return await _finish(conn, owner_id, account_id, op_id, 'partial',
                                                 'доступная история проверена; есть ошибки чтения')
                        continue
                    head['peer'], head['messages'] = peer, messages
                    async with conn.transaction():
                        await _write_gate(conn, owner_id, account_id, account, op_worker, op_id)
                        await _save(conn, owner_id, account_id, op_id, state)
                if head['messages']:
                    mid = head['messages'][0]
                    try:
                        details = await graph(quote(mid, safe=''), {'fields': 'id,created_time,from,to,message,attachments'})
                    except ig.InstagramError as exc:
                        if exc.status not in (404, 409):
                            raise
                        # Недоступность не доказывает удаление. Закрываем только
                        # этот id, чтобы не удерживать за ним остальную историю.
                        next_state = json.loads(json.dumps(state))
                        next_state['pending'][0]['messages'].pop(0)
                        async with conn.transaction():
                            await _write_gate(conn, owner_id, account_id, account, op_worker, op_id)
                            await _save(conn, owner_id, account_id, op_id, next_state, counts={'errors': 1})
                            await _journal(conn, owner_id, op_id, run, mid, 'errors',
                                           'Сообщение недоступно; остальная история продолжается')
                        state = next_state
                        continue
                    message = _history_message(details, mid, account['instagram_id'], head['peer']['id'])
                    await _gate(conn, op_worker, owner_id, op_id)
                    async with conn.transaction():
                        await _write_gate(conn, owner_id, account_id, account, op_worker, op_id)
                        result = await _record_history(conn, owner_id, account_id, head['peer'], message) if message else 'skipped'
                        # Удаляем id только в одной транзакции с сообщением и счётчиком.
                        next_state = json.loads(json.dumps(state))
                        next_state['pending'][0]['messages'].pop(0)
                        await _save(conn, owner_id, account_id, op_id, next_state, counts={result: 1})
                        await _journal(conn, owner_id, op_id, run, mid, result,
                            {'imported': 'Сообщение импортировано', 'existing': 'Сообщение уже было в истории',
                             'skipped': 'Сообщение недоступно или не подтверждено Meta',
                             'errors': 'Исходящее без подтверждения: сообщение истории пропущено'}[result])
                    state = next_state
                    continue
                next_state = json.loads(json.dumps(state))
                next_state['pending'].pop(0)
                complete = not next_state['pending'] and not next_state['next_after']
                if not next_state['pending']:
                    next_state['after'] = next_state['next_after']
                async with conn.transaction():
                    await _write_gate(conn, owner_id, account_id, account, op_worker, op_id)
                    await _save(conn, owner_id, account_id, op_id, next_state, conversations=1, complete=complete)
                state = next_state
                if complete:
                    return await _finish(conn, owner_id, account_id, op_id, 'done', 'доступная история проверена')
    except _Stopped as exc:
        return await _finish(conn, owner_id, account_id, op_id, exc.status, 'проход остановлен; продолжение сохранено')
    except TimeoutError:
        return await _finish(conn, owner_id, account_id, op_id, 'done', 'лимит времени; продолжение сохранено')
    except ig.InstagramError as exc:
        async with conn.transaction():
            durable = await conn.fetchval('''SELECT cursor_enc FROM instagram_sync_state
                WHERE owner_id=$1 AND account_id=$2''', int(owner_id), int(account_id))
            await _save(conn, owner_id, account_id, op_id, _decode(durable), counts={'errors': 1})
            await conn.execute('''INSERT INTO operation_log(op_id,step_num,target,status,message, outcome)
                VALUES ($1,$2,$3,'error',$4,$5)''', int(op_id), sum(run[key] for key in _COUNTERS) + 1,
                               'instagram-sync:read', (_jm := exc.message[:1000]), _outcomes.classify_message(_jm))
        return await _finish(conn, owner_id, account_id, op_id, 'partial', exc.message)


