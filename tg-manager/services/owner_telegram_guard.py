"""Dedicated, identity-verified protection of the owner's Telegram account.

The Infragram PIN protects panel actions. These operations instead use a live
MTProto session for the very same Telegram user as the authenticated owner.
The background watch only observes; it never changes passwords or logs out a
Telegram device automatically.
"""
from __future__ import annotations

import asyncio
import logging
import re
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from services import account_manager, profile_setter_engine, session_watch

log = logging.getLogger(__name__)
INTERVAL_SECONDS = 60
TIMEOUT_SECONDS = 35


class OwnerTelegramError(Exception):
    def __init__(self, message: str, status: int = 503, code: str = 'unavailable'):
        super().__init__(message)
        self.status = status
        self.code = code


def session_hash(value) -> int:
    if not isinstance(value, str) or not re.fullmatch(r'-?\d{1,19}', value):
        raise OwnerTelegramError('Неверный идентификатор устройства', 400, 'invalid_session')
    parsed = int(value)
    if not parsed or not -(2**63) <= parsed < 2**63:
        raise OwnerTelegramError('Неверный идентификатор устройства', 400, 'invalid_session')
    return parsed


async def _find_account(pool, owner_id: int):
    from database import db

    row = await pool.fetchrow(
        """SELECT id, owner_id, tg_user_id, trusted_session_hashes, foreign_session_hashes,
                  reserve_auth_hash, sessions_checked_at
           FROM tg_accounts WHERE owner_id=$1 AND tg_user_id=$1
             AND is_active=TRUE AND session_str IS NOT NULL
           ORDER BY id LIMIT 1""", int(owner_id))
    if not row:
        return None
    record = dict(row)
    if int(record['owner_id']) != owner_id or int(record['tg_user_id']) != owner_id:
        raise OwnerTelegramError('Личный Telegram-аккаунт не подтверждён', 403, 'identity_mismatch')
    full = await db.get_account_for_telethon(pool, int(record['id']), int(owner_id))
    if not full or not full.get('session_str') or int(full.get('owner_id') or 0) != owner_id:
        raise OwnerTelegramError('Сессия личного аккаунта недоступна. Подключите её заново.', 409, 'session_missing')
    return {**full, **record, '_low_risk': True}


@asynccontextmanager
async def _verified_client(pool, owner_id: int):
    acc = await _find_account(pool, int(owner_id))
    if acc is None:
        yield None, None, None
        return
    try:
        client = await profile_setter_engine._connect(acc['session_str'], acc)
    except Exception as exc:  # noqa: BLE001 — transport boundary, no credentials in errors
        log.warning('owner_telegram: connect failed owner=%s type=%s', owner_id, type(exc).__name__)
        raise OwnerTelegramError('Не удалось подключиться к вашему Telegram. Проверьте сессию и прокси.') from None
    try:
        me = await asyncio.wait_for(client.get_me(), 12)
        if me is None or int(getattr(me, 'id', 0) or 0) != int(owner_id):
            raise OwnerTelegramError('Подключён другой Telegram-аккаунт. Защита владельца не включена.', 403, 'identity_mismatch')
        yield client, acc, me
    finally:
        await profile_setter_engine._safe_disconnect(client)


def _monitoring(acc=None):
    checked = acc.get('sessions_checked_at') if acc else None
    return {'interval_seconds': INTERVAL_SECONDS, 'last_checked_at': checked.isoformat() if checked else None,
            'mode': 'notify_only'}


def _unconnected(owner_id):
    return {'connected': False, 'verified': False, 'account': None, 'sessions': [],
            'can_close': False, 'own_created': 0, 'twofa_on': None, 'monitoring': _monitoring(),
            'message': f'Личный Telegram пока не подключён. Добавьте свой аккаунт с Telegram ID {owner_id} в разделе «Аккаунты». Код Infragram не заменяет облачный пароль Telegram.'}


async def _snapshot(client):
    result = await account_manager.authorizations_snapshot(client)
    if result is None:
        raise OwnerTelegramError('Telegram не вернул список устройств. Защита сейчас не проверена.')
    return result


async def inspect_owner(pool, owner_id: int, *, bot=None) -> dict:
    """Fetch actual devices; wrong/live identity is never treated as protected."""
    async with _verified_client(pool, int(owner_id)) as (client, acc, me):
        if client is None:
            return _unconnected(owner_id)
        foreign, own_created = await _snapshot(client)
        twofa = await account_manager.twofa_enabled(client)
        trusted = session_watch.trusted_hashes(acc)
        reserve = int(acc.get('reserve_auth_hash') or 0)
        devices = [{**item, 'hash': str(int(item['hash'])), 'current': False,
                    'trusted': int(item['hash']) in trusted, 'reserve': int(item['hash']) == reserve}
                   for item in foreign]
        devices.insert(0, {'hash': '0', 'device': 'Соединение Infragram', 'platform': '',
                          'app': 'Infragram', 'official': False, 'ip': '', 'country': '',
                          'created': own_created, 'active': 0, 'current': True, 'trusted': True, 'reserve': False})
        # Manual reads must not consume hashes before the background alert.
        recorded = None
        if bot is not None:
            recorded = await session_watch.record(pool, acc, foreign, bot, twofa_on=twofa, own_created=own_created)
            if recorded.get('written') is not True:
                raise OwnerTelegramError('Не удалось сохранить проверку устройств. Повторите позже.',
                                         503, 'monitor_not_saved')
        monitoring = _monitoring(acc)
        monitoring['last_checked_at'] = datetime.now(UTC).isoformat()
        monitoring['recorded'] = recorded.get('written') is True if recorded is not None else None
        return {'connected': True, 'verified': True,
                'account': {'id': int(acc['id']), 'telegram_id': str(me.id),
                            'first_name': str(getattr(me, 'first_name', '') or ''),
                            'phone': str(getattr(me, 'phone', '') or '')},
                'sessions': devices, 'can_close': session_watch.session_old_enough(own_created),
                'own_created': own_created, 'twofa_on': twofa, 'monitoring': monitoring,
                'message': 'Проверены устройства вашего Telegram. Новые входы отслеживаются отдельно от входов в панель Infragram. Автоматическое завершение устройств и смена пароля выключены.'}


async def change_session(pool, owner_id: int, value, *, trust: bool | None = None) -> dict:
    target = session_hash(value)
    if trust is not None and type(trust) is not bool:
        raise OwnerTelegramError('Укажите, доверяете ли вы устройству', 400, 'invalid_trust')
    async with _verified_client(pool, int(owner_id)) as (client, acc, _me):
        if client is None:
            raise OwnerTelegramError('Сначала подключите свой Telegram-аккаунт', 409, 'not_connected')
        foreign, own_created = await _snapshot(client)
        if target not in {int(item['hash']) for item in foreign}:
            raise OwnerTelegramError('Устройство не найдено или это текущее соединение Infragram', 404, 'session_missing')
        if target == int(acc.get('reserve_auth_hash') or 0):
            raise OwnerTelegramError('Запасной ключ защищён от случайного завершения', 409, 'protected_session')
        if trust is not None:
            if trust:
                query = """UPDATE tg_accounts SET trusted_session_hashes=ARRAY(
                    SELECT DISTINCT unnest(COALESCE(trusted_session_hashes, '{}'::bigint[]) || $3::bigint))
                    WHERE id=$1 AND owner_id=$2 AND tg_user_id=$2"""
            else:
                query = """UPDATE tg_accounts SET trusted_session_hashes=array_remove(trusted_session_hashes,$3::bigint)
                    WHERE id=$1 AND owner_id=$2 AND tg_user_id=$2"""
            await pool.execute(query, int(acc['id']), int(owner_id), target)
            return {'ok': True, 'trusted': trust}
        if target in session_watch.trusted_hashes(acc):
            raise OwnerTelegramError('Сначала снимите отметку «Это я» с этого устройства', 409, 'trusted_session')
        if not session_watch.session_old_enough(own_created):
            raise OwnerTelegramError('Telegram не позволяет завершать другие устройства из сеанса моложе 24 часов', 409, 'fresh_session')
        from telethon.tl.functions.account import ResetAuthorizationRequest
        try:
            result = await asyncio.wait_for(client(ResetAuthorizationRequest(hash=target)), 12)
        except Exception as exc:  # noqa: BLE001 — transport boundary, no credentials in errors
            name = type(exc).__name__.upper().replace('_', '')
            message = ('Telegram не даёт завершать другие устройства из сеанса моложе 24 часов'
                       if 'FRESHRESETAUTHORISATIONFORBIDDEN' in name
                       else 'Telegram не подтвердил завершение устройства. Обновите список и повторите позже.')
            raise OwnerTelegramError(message, 409, 'telegram_refused') from None
        if result is not True:
            raise OwnerTelegramError('Telegram не подтвердил завершение устройства', 409, 'telegram_refused')
        await session_watch.drop_one(pool, int(owner_id), int(acc['id']), target)
        return {'ok': True}


async def watch_once(pool, bot=None, *, after_owner: int = 0, limit: int = 100) -> dict:
    """One bounded, rotating page: monitor only identity-matching owner accounts."""
    limit = max(1, min(100, int(limit)))
    rows = await pool.fetch(
        """SELECT DISTINCT owner_id FROM tg_accounts WHERE owner_id=tg_user_id
           AND is_active=TRUE AND session_str IS NOT NULL AND owner_id>$1
           ORDER BY owner_id LIMIT $2""", int(after_owner), limit)
    result = {'checked': 0, 'errors': 0, 'next_owner': 0, 'has_more': len(rows) == limit}
    if bot is None:
        raise OwnerTelegramError('Доставка тревог Telegram не настроена', 503, 'alerts_unavailable')
    semaphore = asyncio.Semaphore(4)

    async def check(row):
        uid = int(row['owner_id'])
        async with semaphore:
            try:
                await asyncio.wait_for(inspect_owner(pool, uid, bot=bot), TIMEOUT_SECONDS)
                return True
            except Exception as exc:  # noqa: BLE001 — a failed account must not stop other owners
                log.warning('owner_telegram: watch failed owner=%s type=%s', uid, type(exc).__name__)
                return False

    results = await asyncio.gather(*(check(row) for row in rows))
    result['checked'] = sum(results)
    result['errors'] = len(results) - result['checked']
    result['next_owner'] = int(rows[-1]['owner_id']) if rows else 0
    return result



async def run_watch(pool, bot=None) -> None:
    after_owner = 0
    while True:
        try:
            result = await watch_once(pool, bot, after_owner=after_owner)
            after_owner = result['next_owner'] if result['has_more'] else 0
        except Exception as exc:  # noqa: BLE001 — transport boundary, no credentials in errors
            log.warning('owner_telegram: watch unavailable type=%s', type(exc).__name__)
        await asyncio.sleep(INTERVAL_SECONDS)
